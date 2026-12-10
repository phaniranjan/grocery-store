"""Add catalogue enrichment staging tables, product nutrition/ingredients, and media provenance.

Revision ID: 0013_catalogue_enrichment
Revises: 0012_customer_engagement
Create Date: 2026-12-09 20:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0013_catalogue_enrichment"
down_revision: str | None = "0012_customer_engagement"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("products", sa.Column("ingredients_text", sa.Text(), nullable=True))
    op.add_column(
        "products",
        sa.Column("nutrition_info", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.create_index(
        "ix_products_barcode",
        "products",
        ["barcode"],
        unique=False,
        postgresql_where=sa.text("barcode IS NOT NULL"),
    )

    op.add_column(
        "catalogue_media_assets",
        sa.Column("source_provider", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "catalogue_media_assets",
        sa.Column("source_external_id", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "catalogue_media_assets",
        sa.Column("source_license", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "catalogue_media_assets",
        sa.Column("source_attribution", sa.Text(), nullable=True),
    )
    op.add_column(
        "catalogue_media_assets",
        sa.Column("source_url", sa.Text(), nullable=True),
    )

    op.create_table(
        "catalogue_enrichments",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("provider_product_id", sa.String(length=128), nullable=False),
        sa.Column("barcode", sa.String(length=32), nullable=False),
        sa.Column("market_relevance", sa.String(length=32), nullable=False),
        sa.Column(
            "sales_markets_tags",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
        sa.Column("source_countries_raw", sa.Text(), nullable=True),
        sa.Column(
            "product_origin_tags",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
        sa.Column("manufacturing_places_raw", sa.Text(), nullable=True),
        sa.Column("database_license", sa.String(length=64), nullable=False),
        sa.Column("database_attribution", sa.Text(), nullable=False),
        sa.Column("normalized_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("raw_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("raw_snapshot_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("raw_snapshot_purged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column("last_error_message", sa.Text(), nullable=True),
        sa.Column("retry_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("retry_claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reviewed_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'PARTIALLY_APPROVED', 'APPROVED', 'REJECTED', "
            "'SUPERSEDED', 'FAILED', 'RETRYING')",
            name="ck_catalogue_enrichments_status",
        ),
        sa.CheckConstraint(
            "market_relevance IN ('IRISH_MARKET', 'UK_AND_COMMON_MARKET', "
            "'NON_IRISH_KNOWN', 'UNKNOWN')",
            name="ck_catalogue_enrichments_market_relevance",
        ),
        sa.CheckConstraint("retry_count >= 0", name="ck_catalogue_enrichments_retry_count"),
        sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["reviewed_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_catalogue_enrichments_idempotency_key",
        "catalogue_enrichments",
        ["idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )
    op.create_index(
        "uq_catalogue_enrichments_pending_product",
        "catalogue_enrichments",
        ["provider", "product_id"],
        unique=True,
        postgresql_where=sa.text("status = 'PENDING' AND product_id IS NOT NULL"),
    )
    op.create_index(
        "uq_catalogue_enrichments_pending_barcode",
        "catalogue_enrichments",
        ["provider", "barcode"],
        unique=True,
        postgresql_where=sa.text("status = 'PENDING' AND product_id IS NULL"),
    )
    op.create_index(
        "ix_catalogue_enrichments_status_fetched",
        "catalogue_enrichments",
        ["status", "fetched_at"],
        unique=False,
    )
    op.create_index(
        "ix_catalogue_enrichments_product_status",
        "catalogue_enrichments",
        ["product_id", "status"],
        unique=False,
    )
    op.create_index(
        "ix_catalogue_enrichments_barcode",
        "catalogue_enrichments",
        ["barcode"],
        unique=False,
    )
    op.create_index(
        "ix_catalogue_enrichments_raw_expires",
        "catalogue_enrichments",
        ["raw_snapshot_expires_at"],
        unique=False,
        postgresql_where=sa.text("raw_snapshot IS NOT NULL"),
    )

    op.create_table(
        "catalogue_enrichment_fields",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("enrichment_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("field_name", sa.String(length=64), nullable=False),
        sa.Column("existing_value", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("proposed_value", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("validation_status", sa.String(length=32), nullable=False),
        sa.Column(
            "validation_errors",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
        sa.Column("review_status", sa.String(length=32), nullable=False),
        sa.Column("field_metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("reviewed_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "field_name IN ('name', 'brand', 'description', 'ingredients_text', "
            "'allergens', 'dietary_tags', 'nutrition_info', 'image')",
            name="ck_catalogue_enrichment_fields_field_name",
        ),
        sa.CheckConstraint(
            "validation_status IN ('VALID', 'INVALID', 'MISSING', 'UNAVAILABLE')",
            name="ck_catalogue_enrichment_fields_validation_status",
        ),
        sa.CheckConstraint(
            "review_status IN ('PENDING', 'APPROVED', 'REJECTED', 'INVALID')",
            name="ck_catalogue_enrichment_fields_review_status",
        ),
        sa.ForeignKeyConstraint(
            ["enrichment_id"], ["catalogue_enrichments.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["reviewed_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "enrichment_id",
            "field_name",
            name="uq_catalogue_enrichment_fields_name",
        ),
    )
    op.create_index(
        "ix_catalogue_enrichment_fields_enrichment_status",
        "catalogue_enrichment_fields",
        ["enrichment_id", "review_status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_catalogue_enrichment_fields_enrichment_status",
        table_name="catalogue_enrichment_fields",
    )
    op.drop_table("catalogue_enrichment_fields")

    op.drop_index("ix_catalogue_enrichments_raw_expires", table_name="catalogue_enrichments")
    op.drop_index("ix_catalogue_enrichments_barcode", table_name="catalogue_enrichments")
    op.drop_index("ix_catalogue_enrichments_product_status", table_name="catalogue_enrichments")
    op.drop_index("ix_catalogue_enrichments_status_fetched", table_name="catalogue_enrichments")
    op.drop_index("uq_catalogue_enrichments_pending_barcode", table_name="catalogue_enrichments")
    op.drop_index("uq_catalogue_enrichments_pending_product", table_name="catalogue_enrichments")
    op.drop_index("uq_catalogue_enrichments_idempotency_key", table_name="catalogue_enrichments")
    op.drop_table("catalogue_enrichments")

    op.drop_column("catalogue_media_assets", "source_url")
    op.drop_column("catalogue_media_assets", "source_attribution")
    op.drop_column("catalogue_media_assets", "source_license")
    op.drop_column("catalogue_media_assets", "source_external_id")
    op.drop_column("catalogue_media_assets", "source_provider")

    op.drop_index("ix_products_barcode", table_name="products")
    op.drop_column("products", "nutrition_info")
    op.drop_column("products", "ingredients_text")
