"""Add suppliers, purchase_orders, and goods_receipts tables for Increment 3G.5.

Revision ID: 0009_suppliers_po_receiving
Revises: 0008_catalogue_media_assets
Create Date: 2026-12-07 15:45:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009_suppliers_po_receiving"
down_revision: str | None = "0008_catalogue_media_assets"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "suppliers",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("code", sa.String(length=40), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("contact_name", sa.String(length=120), nullable=True),
        sa.Column("email", sa.String(length=255), nullable=True),
        sa.Column("phone", sa.String(length=40), nullable=True),
        sa.Column("lead_time_days", sa.Integer(), server_default=sa.text("2"), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("notes", sa.String(length=500), nullable=True),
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
        sa.CheckConstraint("lead_time_days >= 0", name="ck_suppliers_lead_time_days"),
        sa.PrimaryKeyConstraint("id", name="pk_suppliers"),
        sa.UniqueConstraint("code", name="uq_suppliers_code"),
    )

    op.create_table(
        "supplier_products",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("supplier_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("supplier_sku", sa.String(length=64), nullable=True),
        sa.Column("unit_cost_excl_vat", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column(
            "min_order_qty",
            sa.Numeric(precision=10, scale=3),
            server_default=sa.text("1.000"),
            nullable=False,
        ),
        sa.Column("case_size", sa.Numeric(precision=10, scale=3), nullable=True),
        sa.Column("is_preferred", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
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
            "unit_cost_excl_vat >= 0", name="ck_supplier_products_unit_cost_excl_vat"
        ),
        sa.CheckConstraint("min_order_qty > 0", name="ck_supplier_products_min_order_qty"),
        sa.CheckConstraint(
            "case_size IS NULL OR case_size > 0",
            name="ck_supplier_products_case_size",
        ),
        sa.ForeignKeyConstraint(
            ["supplier_id"],
            ["suppliers.id"],
            name="fk_supplier_products_supplier_id_suppliers",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name="fk_supplier_products_product_id_products",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_supplier_products"),
        sa.UniqueConstraint(
            "supplier_id",
            "product_id",
            name="uq_supplier_products_supplier_product",
        ),
    )
    op.create_index(
        "ix_supplier_products_product_id",
        "supplier_products",
        ["product_id"],
        unique=False,
    )

    op.create_table(
        "purchase_orders",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("po_number", sa.String(length=32), nullable=False),
        sa.Column("supplier_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "status",
            sa.String(length=24),
            server_default=sa.text("'DRAFT'"),
            nullable=False,
        ),
        sa.Column("expected_delivery_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.String(length=500), nullable=True),
        sa.Column("created_by_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("submitted_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancellation_reason", sa.String(length=300), nullable=True),
        sa.Column("closed_short_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("closed_short_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_short_reason", sa.String(length=300), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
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
            "status IN ('DRAFT', 'SUBMITTED', 'PARTIALLY_RECEIVED', 'RECEIVED', 'CANCELLED')",
            name="ck_purchase_orders_status",
        ),
        sa.ForeignKeyConstraint(
            ["supplier_id"],
            ["suppliers.id"],
            name="fk_purchase_orders_supplier_id_suppliers",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            name="fk_purchase_orders_created_by_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["submitted_by_user_id"],
            ["users.id"],
            name="fk_purchase_orders_submitted_by_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["cancelled_by_user_id"],
            ["users.id"],
            name="fk_purchase_orders_cancelled_by_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["closed_short_by_user_id"],
            ["users.id"],
            name="fk_purchase_orders_closed_short_by_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_purchase_orders"),
        sa.UniqueConstraint("po_number", name="uq_purchase_orders_po_number"),
    )
    op.create_index(
        "ix_purchase_orders_supplier_status",
        "purchase_orders",
        ["supplier_id", "status"],
        unique=False,
    )
    op.create_index(
        "ix_purchase_orders_status_created",
        "purchase_orders",
        ["status", sa.text("created_at DESC")],
        unique=False,
    )

    op.create_table(
        "purchase_order_items",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("purchase_order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("sku_snapshot", sa.String(length=64), nullable=False),
        sa.Column("product_name_snapshot", sa.String(length=200), nullable=False),
        sa.Column("pricing_unit_snapshot", sa.String(length=16), nullable=False),
        sa.Column("unit_display_label_snapshot", sa.String(length=32), nullable=False),
        sa.Column("supplier_sku_snapshot", sa.String(length=64), nullable=True),
        sa.Column(
            "unit_cost_excl_vat_snapshot",
            sa.Numeric(precision=12, scale=2),
            nullable=False,
        ),
        sa.Column("ordered_qty", sa.Numeric(precision=10, scale=3), nullable=False),
        sa.Column(
            "accepted_qty",
            sa.Numeric(precision=10, scale=3),
            server_default=sa.text("0.000"),
            nullable=False,
        ),
        sa.Column(
            "damaged_qty",
            sa.Numeric(precision=10, scale=3),
            server_default=sa.text("0.000"),
            nullable=False,
        ),
        sa.Column(
            "rejected_qty",
            sa.Numeric(precision=10, scale=3),
            server_default=sa.text("0.000"),
            nullable=False,
        ),
        sa.Column(
            "short_closed_qty",
            sa.Numeric(precision=10, scale=3),
            server_default=sa.text("0.000"),
            nullable=False,
        ),
        sa.Column("outstanding_qty", sa.Numeric(precision=10, scale=3), nullable=False),
        sa.CheckConstraint(
            "pricing_unit_snapshot IN ('UNIT', 'KG')",
            name="ck_purchase_order_items_pricing_unit_snapshot",
        ),
        sa.CheckConstraint(
            "unit_cost_excl_vat_snapshot >= 0",
            name="ck_purchase_order_items_unit_cost_excl_vat_snapshot",
        ),
        sa.CheckConstraint("ordered_qty > 0", name="ck_purchase_order_items_ordered_qty"),
        sa.CheckConstraint("accepted_qty >= 0", name="ck_purchase_order_items_accepted_qty"),
        sa.CheckConstraint("damaged_qty >= 0", name="ck_purchase_order_items_damaged_qty"),
        sa.CheckConstraint("rejected_qty >= 0", name="ck_purchase_order_items_rejected_qty"),
        sa.CheckConstraint(
            "short_closed_qty >= 0",
            name="ck_purchase_order_items_short_closed_qty",
        ),
        sa.CheckConstraint("outstanding_qty >= 0", name="ck_purchase_order_items_outstanding_qty"),
        sa.CheckConstraint(
            "accepted_qty + short_closed_qty + outstanding_qty = ordered_qty",
            name="ck_purchase_order_items_qty_balance",
        ),
        sa.ForeignKeyConstraint(
            ["purchase_order_id"],
            ["purchase_orders.id"],
            name="fk_purchase_order_items_purchase_order_id_purchase_orders",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name="fk_purchase_order_items_product_id_products",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_purchase_order_items"),
        sa.UniqueConstraint("purchase_order_id", "product_id", name="uq_po_items_po_product"),
    )
    op.create_index(
        "ix_po_items_po_id", "purchase_order_items", ["purchase_order_id"], unique=False
    )

    op.create_table(
        "goods_receipts",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("receipt_number", sa.String(length=32), nullable=False),
        sa.Column("purchase_order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("received_by_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("notes", sa.String(length=500), nullable=True),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["purchase_order_id"],
            ["purchase_orders.id"],
            name="fk_goods_receipts_purchase_order_id_purchase_orders",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["received_by_user_id"],
            ["users.id"],
            name="fk_goods_receipts_received_by_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_goods_receipts"),
        sa.UniqueConstraint("receipt_number", name="uq_goods_receipts_receipt_number"),
        sa.UniqueConstraint(
            "purchase_order_id",
            "idempotency_key",
            name="uq_goods_receipts_po_idempotency",
        ),
    )
    op.create_index(
        "ix_goods_receipts_po_received",
        "goods_receipts",
        ["purchase_order_id", sa.text("received_at DESC")],
        unique=False,
    )

    op.create_table(
        "goods_receipt_items",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("goods_receipt_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("purchase_order_item_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "accepted_qty",
            sa.Numeric(precision=10, scale=3),
            server_default=sa.text("0.000"),
            nullable=False,
        ),
        sa.Column(
            "damaged_qty",
            sa.Numeric(precision=10, scale=3),
            server_default=sa.text("0.000"),
            nullable=False,
        ),
        sa.Column(
            "rejected_qty",
            sa.Numeric(precision=10, scale=3),
            server_default=sa.text("0.000"),
            nullable=False,
        ),
        sa.Column("note", sa.String(length=300), nullable=True),
        sa.CheckConstraint("accepted_qty >= 0", name="ck_goods_receipt_items_accepted_qty"),
        sa.CheckConstraint("damaged_qty >= 0", name="ck_goods_receipt_items_damaged_qty"),
        sa.CheckConstraint("rejected_qty >= 0", name="ck_goods_receipt_items_rejected_qty"),
        sa.CheckConstraint(
            "accepted_qty + damaged_qty + rejected_qty > 0",
            name="ck_goods_receipt_items_nonzero",
        ),
        sa.ForeignKeyConstraint(
            ["goods_receipt_id"],
            ["goods_receipts.id"],
            name="fk_goods_receipt_items_goods_receipt_id_goods_receipts",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["purchase_order_item_id"],
            ["purchase_order_items.id"],
            name="fk_goods_receipt_items_po_item_id_purchase_order_items",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name="fk_goods_receipt_items_product_id_products",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_goods_receipt_items"),
        sa.UniqueConstraint(
            "goods_receipt_id",
            "purchase_order_item_id",
            name="uq_goods_receipt_items_receipt_po_item",
        ),
    )


def downgrade() -> None:
    op.drop_table("goods_receipt_items")
    op.drop_index("ix_goods_receipts_po_received", table_name="goods_receipts")
    op.drop_table("goods_receipts")
    op.drop_index("ix_po_items_po_id", table_name="purchase_order_items")
    op.drop_table("purchase_order_items")
    op.drop_index("ix_purchase_orders_status_created", table_name="purchase_orders")
    op.drop_index("ix_purchase_orders_supplier_status", table_name="purchase_orders")
    op.drop_table("purchase_orders")
    op.drop_index("ix_supplier_products_product_id", table_name="supplier_products")
    op.drop_table("supplier_products")
    op.drop_table("suppliers")
