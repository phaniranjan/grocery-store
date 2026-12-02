"""Initial PostgreSQL 16 schema baseline.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-03 00:45:00+00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0001_initial_schema"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    op.create_table(
        "users",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
        sa.UniqueConstraint("email", name="uq_users_email"),
        sa.CheckConstraint(
            "role IN ('CUSTOMER', 'PICKER_STAFF', 'STORE_MANAGER', 'ADMIN')",
            name="ck_users_role",
        ),
    )

    op.create_table(
        "refresh_tokens",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("token_hash", sa.CHAR(length=64), nullable=False),
        sa.Column("family_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("replaced_by_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_refresh_tokens"),
        sa.UniqueConstraint("token_hash", name="uq_refresh_tokens_token_hash"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_refresh_tokens_user_id_users",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["replaced_by_id"],
            ["refresh_tokens.id"],
            name="fk_refresh_tokens_replaced_by_id_refresh_tokens",
        ),
    )
    op.create_index(
        "ix_refresh_tokens_user_family",
        "refresh_tokens",
        ["user_id", "family_id"],
        unique=False,
    )

    op.create_table(
        "password_reset_tokens",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("token_hash", sa.CHAR(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_password_reset_tokens"),
        sa.UniqueConstraint("token_hash", name="uq_password_reset_tokens_token_hash"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_password_reset_tokens_user_id_users",
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "ix_password_reset_tokens_user",
        "password_reset_tokens",
        ["user_id"],
        unique=False,
    )

    op.create_table(
        "customer_profiles",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("first_name", sa.String(length=100), nullable=False),
        sa.Column("last_name", sa.String(length=100), nullable=False),
        sa.Column("phone", sa.String(length=32), nullable=False),
        sa.Column(
            "default_substitution_pref",
            sa.String(length=32),
            server_default=sa.text("'ALLOW_SIMILAR'"),
            nullable=False,
        ),
        sa.Column(
            "marketing_opt_in",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("anonymized_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_customer_profiles"),
        sa.UniqueConstraint("user_id", name="uq_customer_profiles_user_id"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_customer_profiles_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "default_substitution_pref IN ('ALLOW_SIMILAR', 'REFUND')",
            name="ck_customer_profiles_default_substitution_pref",
        ),
    )

    op.create_table(
        "customer_addresses",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("customer_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("label", sa.String(length=64), nullable=False),
        sa.Column("line_1", sa.String(length=200), nullable=False),
        sa.Column("line_2", sa.String(length=200), nullable=True),
        sa.Column("city", sa.String(length=100), nullable=False),
        sa.Column("county", sa.String(length=64), nullable=False),
        sa.Column("eircode", sa.String(length=10), nullable=False),
        sa.Column("delivery_notes", sa.String(length=500), nullable=True),
        sa.Column("is_default", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_customer_addresses"),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customer_profiles.id"],
            name="fk_customer_addresses_customer_id_customer_profiles",
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "ix_customer_addresses_customer_id",
        "customer_addresses",
        ["customer_id"],
        unique=False,
    )
    op.create_index(
        "uq_customer_addresses_default",
        "customer_addresses",
        ["customer_id"],
        unique=True,
        postgresql_where=sa.text("is_default = TRUE"),
    )

    op.create_table(
        "categories",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("parent_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("slug", sa.String(length=140), nullable=False),
        sa.Column("image_url", sa.Text(), nullable=True),
        sa.Column("sort_order", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_categories"),
        sa.UniqueConstraint("slug", name="uq_categories_slug"),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["categories.id"],
            name="fk_categories_parent_id_categories",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("parent_id <> id", name="ck_categories_no_self_parent"),
    )

    op.create_table(
        "tax_categories",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("rate", sa.Numeric(precision=5, scale=4), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_tax_categories"),
        sa.UniqueConstraint("code", name="uq_tax_categories_code"),
        sa.CheckConstraint("rate >= 0 AND rate <= 1", name="ck_tax_categories_rate"),
    )

    op.create_table(
        "products",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("category_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tax_category_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("sku", sa.String(length=64), nullable=False),
        sa.Column("barcode", sa.String(length=64), nullable=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("slug", sa.String(length=220), nullable=False),
        sa.Column("brand", sa.String(length=120), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "pricing_unit",
            sa.String(length=16),
            server_default=sa.text("'UNIT'"),
            nullable=False,
        ),
        sa.Column("unit_display_label", sa.String(length=64), nullable=False),
        sa.Column("estimated_weight_grams", sa.Integer(), nullable=True),
        sa.Column("unit_price_incl_vat", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("compare_at_price", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column(
            "deposit_amount_eur",
            sa.Numeric(precision=12, scale=2),
            server_default=sa.text("0.00"),
            nullable=False,
        ),
        sa.Column(
            "allergens",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column(
            "dietary_tags",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("image_url", sa.Text(), nullable=True),
        sa.Column(
            "is_age_restricted",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_products"),
        sa.UniqueConstraint("sku", name="uq_products_sku"),
        sa.UniqueConstraint("slug", name="uq_products_slug"),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["categories.id"],
            name="fk_products_category_id_categories",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tax_category_id"],
            ["tax_categories.id"],
            name="fk_products_tax_category_id_tax_categories",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("pricing_unit IN ('UNIT', 'KG')", name="ck_products_pricing_unit"),
        sa.CheckConstraint(
            "estimated_weight_grams IS NULL OR estimated_weight_grams > 0",
            name="ck_products_estimated_weight_grams",
        ),
        sa.CheckConstraint(
            "unit_price_incl_vat >= 0",
            name="ck_products_unit_price_incl_vat",
        ),
        sa.CheckConstraint(
            "compare_at_price IS NULL OR compare_at_price >= 0",
            name="ck_products_compare_at_price",
        ),
        sa.CheckConstraint(
            "deposit_amount_eur >= 0",
            name="ck_products_deposit_amount_eur",
        ),
    )
    op.create_index(
        "ix_products_category_active",
        "products",
        ["category_id", "is_active"],
        unique=False,
    )
    op.execute("CREATE INDEX ix_products_name_trgm ON products USING GIN (name gin_trgm_ops)")
    op.execute(
        "CREATE INDEX ix_products_search_tsv ON products USING GIN ("
        "to_tsvector('english', coalesce(name, '') || ' ' || "
        "coalesce(brand, '') || ' ' || coalesce(description, ''))"
        ")"
    )

    op.create_table(
        "inventory_items",
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "on_hand_qty",
            sa.Numeric(precision=10, scale=3),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "reserved_qty",
            sa.Numeric(precision=10, scale=3),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "low_stock_threshold",
            sa.Numeric(precision=10, scale=3),
            server_default=sa.text("5"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("product_id", name="pk_inventory_items"),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name="fk_inventory_items_product_id_products",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("on_hand_qty >= 0", name="ck_inventory_items_on_hand_qty"),
        sa.CheckConstraint(
            "reserved_qty >= 0 AND reserved_qty <= on_hand_qty",
            name="ck_inventory_items_reserved_qty",
        ),
        sa.CheckConstraint(
            "low_stock_threshold >= 0",
            name="ck_inventory_items_low_stock_threshold",
        ),
    )

    op.create_table(
        "inventory_movements",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("delta_qty", sa.Numeric(precision=10, scale=3), nullable=False),
        sa.Column("reason", sa.String(length=32), nullable=False),
        sa.Column("reference_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("note", sa.String(length=300), nullable=True),
        sa.Column("actor_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_inventory_movements"),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name="fk_inventory_movements_product_id_products",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["users.id"],
            name="fk_inventory_movements_actor_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "reason IN ('RESTOCK', 'STOCK_TAKE', 'ORDER_COMMIT', "
            "'ORDER_CANCEL', 'DAMAGE', 'EXPIRY')",
            name="ck_inventory_movements_reason",
        ),
    )
    op.create_index(
        "ix_inventory_movements_product_created",
        "inventory_movements",
        ["product_id", sa.text("created_at DESC")],
        unique=False,
    )

    op.create_table(
        "store_settings",
        sa.Column("id", sa.SmallInteger(), server_default=sa.text("1"), nullable=False),
        sa.Column("store_name", sa.String(length=150), nullable=False),
        sa.Column(
            "min_order_eur",
            sa.Numeric(precision=12, scale=2),
            server_default=sa.text("0.00"),
            nullable=False,
        ),
        sa.Column(
            "delivery_fee_eur",
            sa.Numeric(precision=12, scale=2),
            server_default=sa.text("0.00"),
            nullable=False,
        ),
        sa.Column("free_delivery_threshold_eur", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column(
            "collection_fee_eur",
            sa.Numeric(precision=12, scale=2),
            server_default=sa.text("0.00"),
            nullable=False,
        ),
        sa.Column("delivery_vat_mode", sa.String(length=32), nullable=True),
        sa.Column("vat_rounding_mode", sa.String(length=32), nullable=True),
        sa.Column(
            "tax_config_confirmed",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("tax_confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "allowed_eircode_prefixes",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_store_settings"),
        sa.CheckConstraint("id = 1", name="ck_store_settings_singleton"),
        sa.CheckConstraint("min_order_eur >= 0", name="ck_store_settings_min_order_eur"),
        sa.CheckConstraint("delivery_fee_eur >= 0", name="ck_store_settings_delivery_fee_eur"),
        sa.CheckConstraint(
            "free_delivery_threshold_eur IS NULL OR free_delivery_threshold_eur >= 0",
            name="ck_store_settings_free_delivery_threshold_eur",
        ),
        sa.CheckConstraint("collection_fee_eur >= 0", name="ck_store_settings_collection_fee_eur"),
        sa.CheckConstraint(
            "delivery_vat_mode IS NULL OR "
            "delivery_vat_mode IN ('STANDARD_23', 'PROPORTIONAL', 'ZERO_OR_EXEMPT')",
            name="ck_store_settings_delivery_vat_mode",
        ),
        sa.CheckConstraint(
            "vat_rounding_mode IS NULL OR vat_rounding_mode IN ('LINE_LEVEL', 'BUCKET_LEVEL')",
            name="ck_store_settings_vat_rounding_mode",
        ),
        sa.CheckConstraint(
            "tax_config_confirmed = FALSE OR "
            "(delivery_vat_mode IS NOT NULL AND vat_rounding_mode IS NOT NULL)",
            name="ck_store_settings_tax_confirmed",
        ),
    )

    op.create_table(
        "promotions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("code", sa.String(length=40), nullable=False),
        sa.Column("discount_type", sa.String(length=16), nullable=False),
        sa.Column("discount_value", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column(
            "min_order_eur",
            sa.Numeric(precision=12, scale=2),
            server_default=sa.text("0.00"),
            nullable=False,
        ),
        sa.Column("max_discount_eur", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("max_total_uses", sa.Integer(), nullable=True),
        sa.Column(
            "max_uses_per_customer",
            sa.Integer(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column("current_uses", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_promotions"),
        sa.UniqueConstraint("code", name="uq_promotions_code"),
        sa.CheckConstraint(
            "discount_type IN ('PERCENTAGE', 'FIXED_AMOUNT')",
            name="ck_promotions_discount_type",
        ),
        sa.CheckConstraint("discount_value > 0", name="ck_promotions_discount_value"),
        sa.CheckConstraint("min_order_eur >= 0", name="ck_promotions_min_order_eur"),
        sa.CheckConstraint(
            "max_discount_eur IS NULL OR max_discount_eur > 0",
            name="ck_promotions_max_discount_eur",
        ),
        sa.CheckConstraint(
            "max_total_uses IS NULL OR max_total_uses > 0",
            name="ck_promotions_max_total_uses",
        ),
        sa.CheckConstraint("max_uses_per_customer > 0", name="ck_promotions_max_uses_per_customer"),
        sa.CheckConstraint("current_uses >= 0", name="ck_promotions_current_uses"),
        sa.CheckConstraint("ends_at > starts_at", name="ck_promotions_dates"),
    )

    op.create_table(
        "carts",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("customer_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("promo_code", sa.String(length=40), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_carts"),
        sa.UniqueConstraint("customer_id", name="uq_carts_customer_id"),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customer_profiles.id"],
            name="fk_carts_customer_id_customer_profiles",
            ondelete="CASCADE",
        ),
    )

    op.create_table(
        "cart_items",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("cart_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("quantity", sa.Numeric(precision=10, scale=3), nullable=False),
        sa.Column(
            "substitution_pref",
            sa.String(length=32),
            server_default=sa.text("'ALLOW_SIMILAR'"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_cart_items"),
        sa.UniqueConstraint("cart_id", "product_id", name="uq_cart_items_cart_product"),
        sa.ForeignKeyConstraint(
            ["cart_id"],
            ["carts.id"],
            name="fk_cart_items_cart_id_carts",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name="fk_cart_items_product_id_products",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("quantity > 0", name="ck_cart_items_quantity"),
        sa.CheckConstraint(
            "substitution_pref IN ('ALLOW_SIMILAR', 'REFUND')",
            name="ck_cart_items_substitution_pref",
        ),
    )

    op.create_table(
        "fulfilment_slots",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("slot_type", sa.String(length=16), nullable=False),
        sa.Column("slot_date", sa.Date(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cutoff_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("max_orders", sa.Integer(), nullable=False),
        sa.Column("reserved_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("is_blocked", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_fulfilment_slots"),
        sa.UniqueConstraint("slot_type", "starts_at", name="uq_slots_type_starts"),
        sa.CheckConstraint(
            "slot_type IN ('DELIVERY', 'COLLECTION')",
            name="ck_fulfilment_slots_slot_type",
        ),
        sa.CheckConstraint("max_orders > 0", name="ck_fulfilment_slots_max_orders"),
        sa.CheckConstraint(
            "reserved_count >= 0 AND reserved_count <= max_orders",
            name="ck_fulfilment_slots_reserved_count",
        ),
        sa.CheckConstraint(
            "ends_at > starts_at AND cutoff_at <= starts_at",
            name="ck_slots_window",
        ),
    )
    op.create_index(
        "ix_slots_date_type",
        "fulfilment_slots",
        ["slot_date", "slot_type"],
        unique=False,
        postgresql_where=sa.text("is_blocked = FALSE"),
    )

    op.create_table(
        "orders",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("order_number", sa.String(length=32), nullable=False),
        sa.Column("customer_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("slot_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("promotion_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("fulfilment_type", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("subtotal_incl_vat", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column(
            "discount_amount",
            sa.Numeric(precision=12, scale=2),
            server_default=sa.text("0.00"),
            nullable=False,
        ),
        sa.Column(
            "delivery_fee_incl_vat",
            sa.Numeric(precision=12, scale=2),
            server_default=sa.text("0.00"),
            nullable=False,
        ),
        sa.Column(
            "delivery_fee_vat",
            sa.Numeric(precision=12, scale=2),
            server_default=sa.text("0.00"),
            nullable=False,
        ),
        sa.Column(
            "deposit_total",
            sa.Numeric(precision=12, scale=2),
            server_default=sa.text("0.00"),
            nullable=False,
        ),
        sa.Column("vat_total", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("total_amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("customer_notes", sa.String(length=500), nullable=True),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_orders"),
        sa.UniqueConstraint("order_number", name="uq_orders_order_number"),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customer_profiles.id"],
            name="fk_orders_customer_id_customer_profiles",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["slot_id"],
            ["fulfilment_slots.id"],
            name="fk_orders_slot_id_fulfilment_slots",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["promotion_id"],
            ["promotions.id"],
            name="fk_orders_promotion_id_promotions",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "fulfilment_type IN ('DELIVERY', 'COLLECTION')",
            name="ck_orders_fulfilment_type",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING_PAYMENT', 'CONFIRMED', 'PICKING', 'PACKED', "
            "'OUT_FOR_DELIVERY', 'DELIVERED', 'READY_FOR_COLLECTION', 'COLLECTED', "
            "'CANCELLED', 'PARTIALLY_REFUNDED')",
            name="ck_orders_status",
        ),
        sa.CheckConstraint("subtotal_incl_vat >= 0", name="ck_orders_subtotal_incl_vat"),
        sa.CheckConstraint("discount_amount >= 0", name="ck_orders_discount_amount"),
        sa.CheckConstraint("delivery_fee_incl_vat >= 0", name="ck_orders_delivery_fee_incl_vat"),
        sa.CheckConstraint("delivery_fee_vat >= 0", name="ck_orders_delivery_fee_vat"),
        sa.CheckConstraint("deposit_total >= 0", name="ck_orders_deposit_total"),
        sa.CheckConstraint("vat_total >= 0", name="ck_orders_vat_total"),
        sa.CheckConstraint("total_amount >= 0", name="ck_orders_total_amount"),
    )
    op.create_index(
        "ix_orders_customer_created",
        "orders",
        ["customer_id", sa.text("created_at DESC")],
        unique=False,
    )
    op.create_index("ix_orders_status_slot", "orders", ["status", "slot_id"], unique=False)

    op.create_table(
        "order_items",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("product_name_snapshot", sa.String(length=200), nullable=False),
        sa.Column("sku_snapshot", sa.String(length=64), nullable=False),
        sa.Column("tax_category_code_snapshot", sa.String(length=32), nullable=False),
        sa.Column("pricing_unit", sa.String(length=16), nullable=False),
        sa.Column("ordered_qty", sa.Numeric(precision=10, scale=3), nullable=False),
        sa.Column("picked_qty", sa.Numeric(precision=10, scale=3), nullable=True),
        sa.Column("actual_weight_grams", sa.Integer(), nullable=True),
        sa.Column("unit_price_incl_vat", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column(
            "discount_allocated",
            sa.Numeric(precision=12, scale=2),
            server_default=sa.text("0.00"),
            nullable=False,
        ),
        sa.Column("vat_rate", sa.Numeric(precision=5, scale=4), nullable=False),
        sa.Column("vat_amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column(
            "deposit_amount",
            sa.Numeric(precision=12, scale=2),
            server_default=sa.text("0.00"),
            nullable=False,
        ),
        sa.Column("line_total", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("substitution_pref", sa.String(length=32), nullable=False),
        sa.Column(
            "pick_status",
            sa.String(length=32),
            server_default=sa.text("'PENDING'"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_order_items"),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_order_items_order_id_orders",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name="fk_order_items_product_id_products",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("pricing_unit IN ('UNIT', 'KG')", name="ck_order_items_pricing_unit"),
        sa.CheckConstraint("ordered_qty > 0", name="ck_order_items_ordered_qty"),
        sa.CheckConstraint(
            "picked_qty IS NULL OR picked_qty >= 0",
            name="ck_order_items_picked_qty",
        ),
        sa.CheckConstraint(
            "actual_weight_grams IS NULL OR actual_weight_grams >= 0",
            name="ck_order_items_actual_weight_grams",
        ),
        sa.CheckConstraint("unit_price_incl_vat >= 0", name="ck_order_items_unit_price_incl_vat"),
        sa.CheckConstraint("discount_allocated >= 0", name="ck_order_items_discount_allocated"),
        sa.CheckConstraint("vat_rate >= 0", name="ck_order_items_vat_rate"),
        sa.CheckConstraint("vat_amount >= 0", name="ck_order_items_vat_amount"),
        sa.CheckConstraint("deposit_amount >= 0", name="ck_order_items_deposit_amount"),
        sa.CheckConstraint("line_total >= 0", name="ck_order_items_line_total"),
        sa.CheckConstraint(
            "substitution_pref IN ('ALLOW_SIMILAR', 'REFUND')",
            name="ck_order_items_substitution_pref",
        ),
        sa.CheckConstraint(
            "pick_status IN ('PENDING', 'PICKED', 'SUBSTITUTED', 'OUT_OF_STOCK')",
            name="ck_order_items_pick_status",
        ),
    )
    op.create_index("ix_order_items_order_id", "order_items", ["order_id"], unique=False)

    op.create_table(
        "stock_reservations",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("qty", sa.Numeric(precision=10, scale=3), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_stock_reservations"),
        sa.UniqueConstraint(
            "order_id",
            "product_id",
            name="uq_stock_reservations_order_product",
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_stock_reservations_order_id_orders",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name="fk_stock_reservations_product_id_products",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("qty > 0", name="ck_stock_reservations_qty"),
        sa.CheckConstraint(
            "status IN ('ACTIVE', 'COMMITTED', 'RELEASED', 'EXPIRED')",
            name="ck_stock_reservations_status",
        ),
    )
    op.create_index(
        "ix_stock_reservations_active_exp",
        "stock_reservations",
        ["expires_at"],
        unique=False,
        postgresql_where=sa.text("status = 'ACTIVE'"),
    )

    op.create_table(
        "substitution_records",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("order_item_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("original_product_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("substitute_product_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("substitute_name_snapshot", sa.String(length=200), nullable=False),
        sa.Column("original_unit_price", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("substitute_unit_price", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column(
            "refund_delta_eur",
            sa.Numeric(precision=12, scale=2),
            server_default=sa.text("0.00"),
            nullable=False,
        ),
        sa.Column("picker_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_substitution_records"),
        sa.UniqueConstraint("order_item_id", name="uq_substitution_records_order_item_id"),
        sa.ForeignKeyConstraint(
            ["order_item_id"],
            ["order_items.id"],
            name="fk_substitution_records_order_item_id_order_items",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["original_product_id"],
            ["products.id"],
            name="fk_substitution_records_original_product_id_products",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["substitute_product_id"],
            ["products.id"],
            name="fk_substitution_records_substitute_product_id_products",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["picker_user_id"],
            ["users.id"],
            name="fk_substitution_records_picker_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("refund_delta_eur >= 0", name="ck_substitution_records_refund_delta"),
    )

    op.create_table(
        "order_status_history",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("from_status", sa.String(length=32), nullable=True),
        sa.Column("to_status", sa.String(length=32), nullable=False),
        sa.Column("changed_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("reason", sa.String(length=300), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_order_status_history"),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_order_status_history_order_id_orders",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["changed_by_user_id"],
            ["users.id"],
            name="fk_order_status_history_changed_by_user_id_users",
            ondelete="RESTRICT",
        ),
    )
    op.create_index(
        "ix_order_status_history_order",
        "order_status_history",
        ["order_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "delivery_fulfilments",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("recipient_name", sa.String(length=200), nullable=False),
        sa.Column("phone", sa.String(length=32), nullable=False),
        sa.Column("line_1", sa.String(length=200), nullable=False),
        sa.Column("line_2", sa.String(length=200), nullable=True),
        sa.Column("city", sa.String(length=100), nullable=False),
        sa.Column("county", sa.String(length=64), nullable=False),
        sa.Column("eircode", sa.String(length=10), nullable=False),
        sa.Column("delivery_notes", sa.String(length=500), nullable=True),
        sa.Column("driver_name", sa.String(length=120), nullable=True),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default=sa.text("'PENDING'"),
            nullable=False,
        ),
        sa.Column("pii_masked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_delivery_fulfilments"),
        sa.UniqueConstraint("order_id", name="uq_delivery_fulfilments_order_id"),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_delivery_fulfilments_order_id_orders",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'FAILED')",
            name="ck_delivery_fulfilments_status",
        ),
    )

    op.create_table(
        "collection_fulfilments",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("pickup_code", sa.String(length=12), nullable=False),
        sa.Column("staging_zone", sa.String(length=64), nullable=True),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default=sa.text("'STAGING'"),
            nullable=False,
        ),
        sa.Column("ready_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verified_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_collection_fulfilments"),
        sa.UniqueConstraint("order_id", name="uq_collection_fulfilments_order_id"),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_collection_fulfilments_order_id_orders",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["verified_by_user_id"],
            ["users.id"],
            name="fk_collection_fulfilments_verified_by_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "status IN ('STAGING', 'READY', 'COLLECTED')",
            name="ck_collection_fulfilments_status",
        ),
    )

    op.create_table(
        "payments",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("stripe_payment_intent_id", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("amount_authorized", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column(
            "amount_captured",
            sa.Numeric(precision=12, scale=2),
            server_default=sa.text("0.00"),
            nullable=False,
        ),
        sa.Column(
            "amount_refunded",
            sa.Numeric(precision=12, scale=2),
            server_default=sa.text("0.00"),
            nullable=False,
        ),
        sa.Column(
            "currency",
            sa.CHAR(length=3),
            server_default=sa.text("'EUR'"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_payments"),
        sa.UniqueConstraint("order_id", name="uq_payments_order_id"),
        sa.UniqueConstraint(
            "stripe_payment_intent_id",
            name="uq_payments_stripe_payment_intent_id",
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_payments_order_id_orders",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "status IN ('REQUIRES_PAYMENT', 'AUTHORIZED', 'SUCCEEDED', "
            "'FAILED', 'CANCELLED', 'PARTIALLY_REFUNDED', 'REFUNDED')",
            name="ck_payments_status",
        ),
        sa.CheckConstraint("amount_authorized >= 0", name="ck_payments_amount_authorized"),
        sa.CheckConstraint("amount_captured >= 0", name="ck_payments_amount_captured"),
        sa.CheckConstraint(
            "amount_refunded >= 0 AND amount_refunded <= amount_captured",
            name="ck_payments_amount_refunded",
        ),
        sa.CheckConstraint("currency = 'EUR'", name="ck_payments_currency"),
    )

    op.create_table(
        "refunds",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("payment_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("stripe_refund_id", sa.String(length=128), nullable=True),
        sa.Column("amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("reason", sa.String(length=200), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("initiated_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_refunds"),
        sa.UniqueConstraint("stripe_refund_id", name="uq_refunds_stripe_refund_id"),
        sa.ForeignKeyConstraint(
            ["payment_id"],
            ["payments.id"],
            name="fk_refunds_payment_id_payments",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_refunds_order_id_orders",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["initiated_by_user_id"],
            ["users.id"],
            name="fk_refunds_initiated_by_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("amount > 0", name="ck_refunds_amount"),
        sa.CheckConstraint(
            "status IN ('PENDING', 'SUCCEEDED', 'FAILED')",
            name="ck_refunds_status",
        ),
    )

    op.create_table(
        "webhook_events",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("stripe_event_id", sa.String(length=128), nullable=False),
        sa.Column("event_type", sa.String(length=100), nullable=False),
        sa.Column("payload_hash", sa.CHAR(length=64), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default=sa.text("'RECEIVED'"),
            nullable=False,
        ),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_webhook_events"),
        sa.UniqueConstraint("stripe_event_id", name="uq_webhook_events_stripe_event_id"),
        sa.CheckConstraint(
            "status IN ('RECEIVED', 'PROCESSED', 'FAILED')",
            name="ck_webhook_events_status",
        ),
        sa.CheckConstraint(
            "(status = 'PROCESSED' AND processed_at IS NOT NULL) OR (status <> 'PROCESSED')",
            name="ck_webhook_processed_at",
        ),
    )

    op.create_table(
        "idempotency_keys",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("key", sa.String(length=128), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("endpoint", sa.String(length=120), nullable=False),
        sa.Column("request_hash", sa.CHAR(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("response_status", sa.Integer(), nullable=True),
        sa.Column("response_body", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_idempotency_keys"),
        sa.UniqueConstraint(
            "user_id",
            "endpoint",
            "key",
            name="uq_idempotency_user_endpoint_key",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_idempotency_keys_user_id_users",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "status IN ('IN_PROGRESS', 'COMPLETED')",
            name="ck_idempotency_keys_status",
        ),
    )

    op.create_table(
        "promotion_redemptions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("promotion_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("customer_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("discount_applied_eur", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_promotion_redemptions"),
        sa.UniqueConstraint("order_id", name="uq_promotion_redemptions_order_id"),
        sa.ForeignKeyConstraint(
            ["promotion_id"],
            ["promotions.id"],
            name="fk_promotion_redemptions_promotion_id_promotions",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customer_profiles.id"],
            name="fk_promotion_redemptions_customer_id_customer_profiles",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_promotion_redemptions_order_id_orders",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "discount_applied_eur >= 0",
            name="ck_promotion_redemptions_discount_applied_eur",
        ),
    )
    op.create_index(
        "ix_promo_redemptions_promo_cust",
        "promotion_redemptions",
        ["promotion_id", "customer_id"],
        unique=False,
    )

    op.create_table(
        "device_tokens",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("platform", sa.String(length=16), nullable=False),
        sa.Column("fcm_token", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "last_seen_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_device_tokens"),
        sa.UniqueConstraint("fcm_token", name="uq_device_tokens_fcm_token"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_device_tokens_user_id_users",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("platform IN ('ANDROID', 'IOS')", name="ck_device_tokens_platform"),
    )

    op.create_table(
        "outbox_jobs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("job_type", sa.String(length=64), nullable=False),
        sa.Column("dedupe_key", sa.String(length=160), nullable=True),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default=sa.text("'PENDING'"),
            nullable=False,
        ),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("max_attempts", sa.Integer(), server_default=sa.text("5"), nullable=False),
        sa.Column(
            "next_retry_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("locked_by", sa.String(length=100), nullable=True),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dead_lettered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_outbox_jobs"),
        sa.UniqueConstraint("dedupe_key", name="uq_outbox_jobs_dedupe_key"),
        sa.CheckConstraint(
            "status IN ('PENDING', 'PROCESSING', 'SENT', 'DEAD_LETTER')",
            name="ck_outbox_jobs_status",
        ),
        sa.CheckConstraint("attempts >= 0", name="ck_outbox_jobs_attempts"),
        sa.CheckConstraint("max_attempts > 0", name="ck_outbox_jobs_max_attempts"),
    )
    op.create_index(
        "ix_outbox_jobs_poll",
        "outbox_jobs",
        ["next_retry_at"],
        unique=False,
        postgresql_where=sa.text("status = 'PENDING'"),
    )
    op.create_index(
        "ix_outbox_jobs_stuck",
        "outbox_jobs",
        ["lease_expires_at"],
        unique=False,
        postgresql_where=sa.text("status = 'PROCESSING'"),
    )

    op.create_table(
        "reconciliation_runs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("stripe_net_eur", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("ledger_net_eur", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column(
            "discrepancy_count",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "discrepancies_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_reconciliation_runs"),
        sa.CheckConstraint(
            "status IN ('MATCHED', 'MISMATCH_FOUND')",
            name="ck_reconciliation_runs_status",
        ),
    )

    op.create_table(
        "audit_logs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("actor_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("actor_role", sa.String(length=32), nullable=True),
        sa.Column("action", sa.String(length=80), nullable=False),
        sa.Column("entity_type", sa.String(length=64), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("before_state", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("after_state", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("ip_address", postgresql.INET(), nullable=True),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_audit_logs"),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["users.id"],
            name="fk_audit_logs_actor_user_id_users",
            ondelete="RESTRICT",
        ),
    )
    op.create_index(
        "ix_audit_logs_entity",
        "audit_logs",
        ["entity_type", "entity_id", sa.text("created_at DESC")],
        unique=False,
    )

    op.execute(
        """
        CREATE FUNCTION prevent_audit_logs_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            RAISE EXCEPTION 'audit_logs is append-only; % is prohibited', TG_OP;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_audit_logs_immutable
        BEFORE UPDATE OR DELETE ON audit_logs
        FOR EACH ROW
        EXECUTE FUNCTION prevent_audit_logs_mutation();
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_audit_logs_immutable ON audit_logs")
    op.execute("DROP FUNCTION IF EXISTS prevent_audit_logs_mutation()")

    op.drop_table("audit_logs")
    op.drop_table("reconciliation_runs")
    op.drop_table("outbox_jobs")
    op.drop_table("device_tokens")
    op.drop_table("promotion_redemptions")
    op.drop_table("idempotency_keys")
    op.drop_table("webhook_events")
    op.drop_table("refunds")
    op.drop_table("payments")
    op.drop_table("collection_fulfilments")
    op.drop_table("delivery_fulfilments")
    op.drop_table("order_status_history")
    op.drop_table("substitution_records")
    op.drop_table("stock_reservations")
    op.drop_table("order_items")
    op.drop_table("orders")
    op.drop_table("fulfilment_slots")
    op.drop_table("cart_items")
    op.drop_table("carts")
    op.drop_table("promotions")
    op.drop_table("store_settings")
    op.drop_table("inventory_movements")
    op.drop_table("inventory_items")
    op.drop_table("products")
    op.drop_table("tax_categories")
    op.drop_table("categories")
    op.drop_table("customer_addresses")
    op.drop_table("customer_profiles")
    op.drop_table("password_reset_tokens")
    op.drop_table("refresh_tokens")
    op.drop_table("users")
