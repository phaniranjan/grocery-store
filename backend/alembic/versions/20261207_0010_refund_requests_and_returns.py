"""Add refund_requests, return_requests, and RETURN_RESTOCK constraint for Increment 3G.7.

Revision ID: 0010_refund_requests_and_returns
Revises: 0009_suppliers_po_receiving
Create Date: 2026-12-07 18:50:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010_refund_requests_and_returns"
down_revision: str | None = "0009_suppliers_po_receiving"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("reason", "inventory_movements", type_="check")
    op.create_check_constraint(
        "reason",
        "inventory_movements",
        "reason IN ('RESTOCK', 'RETURN_RESTOCK', 'STOCK_TAKE', 'ORDER_COMMIT', "
        "'ORDER_CANCEL', 'DAMAGE', 'EXPIRY')",
    )

    op.create_table(
        "refund_requests",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("request_number", sa.String(length=32), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("customer_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("requested_by_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("reason_code", sa.String(length=40), nullable=False),
        sa.Column("reason", sa.String(length=300), nullable=False),
        sa.Column(
            "requires_return",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("requested_amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("approved_amount", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("refund_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("approval_idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("reviewed_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approved_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rejected_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("rejected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolution_note", sa.String(length=300), nullable=True),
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
            "status IN ('REQUESTED', 'UNDER_REVIEW', 'APPROVED', 'REFUNDED', 'REJECTED', "
            "'CANCELLED')",
            name="ck_refund_requests_status",
        ),
        sa.CheckConstraint(
            "reason_code IN ('MISSING_ITEM', 'DAMAGED_OR_SPOILED', 'WRONG_ITEM', "
            "'QUALITY_ISSUE', 'LATE_DELIVERY', 'CHANGED_MIND', 'OTHER')",
            name="ck_refund_requests_reason_code",
        ),
        sa.CheckConstraint("requested_amount > 0", name="ck_refund_requests_requested_amount"),
        sa.CheckConstraint(
            "approved_amount IS NULL OR approved_amount > 0",
            name="ck_refund_requests_approved_amount",
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_refund_requests_order_id_orders",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customer_profiles.id"],
            name="fk_refund_requests_customer_id_customer_profiles",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["requested_by_user_id"],
            ["users.id"],
            name="fk_refund_requests_requested_by_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["refund_id"],
            ["refunds.id"],
            name="fk_refund_requests_refund_id_refunds",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["reviewed_by_user_id"],
            ["users.id"],
            name="fk_refund_requests_reviewed_by_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["approved_by_user_id"],
            ["users.id"],
            name="fk_refund_requests_approved_by_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["rejected_by_user_id"],
            ["users.id"],
            name="fk_refund_requests_rejected_by_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["cancelled_by_user_id"],
            ["users.id"],
            name="fk_refund_requests_cancelled_by_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_refund_requests"),
        sa.UniqueConstraint("request_number", name="uq_refund_requests_request_number"),
        sa.UniqueConstraint("refund_id", name="uq_refund_requests_refund_id"),
    )
    op.create_index(
        "ix_refund_requests_order_created",
        "refund_requests",
        ["order_id", sa.text("created_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_refund_requests_status_created",
        "refund_requests",
        ["status", sa.text("created_at DESC")],
        unique=False,
    )

    op.create_table(
        "refund_request_items",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("refund_request_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_item_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("requested_qty", sa.Numeric(precision=10, scale=3), nullable=False),
        sa.Column("requested_amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("approved_amount", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("reason", sa.String(length=200), nullable=True),
        sa.CheckConstraint("requested_qty > 0", name="ck_refund_request_items_requested_qty"),
        sa.CheckConstraint("requested_amount > 0", name="ck_refund_request_items_requested_amount"),
        sa.CheckConstraint(
            "approved_amount IS NULL OR approved_amount >= 0",
            name="ck_refund_request_items_approved_amount",
        ),
        sa.ForeignKeyConstraint(
            ["refund_request_id"],
            ["refund_requests.id"],
            name="fk_refund_request_items_refund_request_id_refund_requests",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["order_item_id"],
            ["order_items.id"],
            name="fk_refund_request_items_order_item_id_order_items",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name="fk_refund_request_items_product_id_products",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_refund_request_items"),
        sa.UniqueConstraint(
            "refund_request_id",
            "order_item_id",
            name="uq_refund_request_items_req_order_item",
        ),
    )

    op.create_table(
        "return_requests",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("return_number", sa.String(length=32), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("customer_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("refund_request_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("requested_by_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("return_method", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("reason", sa.String(length=300), nullable=False),
        sa.Column("receive_idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("inspect_idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("authorized_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("authorized_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("received_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("inspected_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("inspected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rejected_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("rejected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.String(length=500), nullable=True),
        sa.Column("inspection_notes", sa.String(length=500), nullable=True),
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
            "return_method IN ('IN_STORE_DROP_OFF', 'DRIVER_PICKUP')",
            name="ck_return_requests_return_method",
        ),
        sa.CheckConstraint(
            "status IN ('REQUESTED', 'AUTHORIZED', 'RECEIVED', 'INSPECTED', 'REJECTED', "
            "'CANCELLED')",
            name="ck_return_requests_status",
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_return_requests_order_id_orders",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customer_profiles.id"],
            name="fk_return_requests_customer_id_customer_profiles",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["refund_request_id"],
            ["refund_requests.id"],
            name="fk_return_requests_refund_request_id_refund_requests",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["requested_by_user_id"],
            ["users.id"],
            name="fk_return_requests_requested_by_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["authorized_by_user_id"],
            ["users.id"],
            name="fk_return_requests_authorized_by_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["received_by_user_id"],
            ["users.id"],
            name="fk_return_requests_received_by_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["inspected_by_user_id"],
            ["users.id"],
            name="fk_return_requests_inspected_by_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["rejected_by_user_id"],
            ["users.id"],
            name="fk_return_requests_rejected_by_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["cancelled_by_user_id"],
            ["users.id"],
            name="fk_return_requests_cancelled_by_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_return_requests"),
        sa.UniqueConstraint("return_number", name="uq_return_requests_return_number"),
    )
    op.create_index(
        "ix_return_requests_order_created",
        "return_requests",
        ["order_id", sa.text("created_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_return_requests_status_created",
        "return_requests",
        ["status", sa.text("created_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_return_requests_refund_request_id",
        "return_requests",
        ["refund_request_id"],
        unique=False,
    )

    op.create_table(
        "return_items",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("return_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_item_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("sku_snapshot", sa.String(length=64), nullable=False),
        sa.Column("product_name_snapshot", sa.String(length=200), nullable=False),
        sa.Column("pricing_unit_snapshot", sa.String(length=16), nullable=False),
        sa.Column("requested_qty", sa.Numeric(precision=10, scale=3), nullable=False),
        sa.Column(
            "received_qty",
            sa.Numeric(precision=10, scale=3),
            server_default=sa.text("0.000"),
            nullable=False,
        ),
        sa.Column(
            "restockable_qty",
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
            "disposed_qty",
            sa.Numeric(precision=10, scale=3),
            server_default=sa.text("0.000"),
            nullable=False,
        ),
        sa.Column("inspection_note", sa.String(length=300), nullable=True),
        sa.CheckConstraint(
            "pricing_unit_snapshot IN ('UNIT', 'KG')",
            name="ck_return_items_pricing_unit_snapshot",
        ),
        sa.CheckConstraint("requested_qty > 0", name="ck_return_items_requested_qty"),
        sa.CheckConstraint(
            "received_qty >= 0 AND received_qty <= requested_qty",
            name="ck_return_items_received_qty",
        ),
        sa.CheckConstraint("restockable_qty >= 0", name="ck_return_items_restockable_qty"),
        sa.CheckConstraint("damaged_qty >= 0", name="ck_return_items_damaged_qty"),
        sa.CheckConstraint("disposed_qty >= 0", name="ck_return_items_disposed_qty"),
        sa.CheckConstraint(
            "restockable_qty + damaged_qty + disposed_qty <= received_qty",
            name="ck_return_items_inspection_le_received",
        ),
        sa.ForeignKeyConstraint(
            ["return_id"],
            ["return_requests.id"],
            name="fk_return_items_return_id_return_requests",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["order_item_id"],
            ["order_items.id"],
            name="fk_return_items_order_item_id_order_items",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name="fk_return_items_product_id_products",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_return_items"),
        sa.UniqueConstraint("return_id", "order_item_id", name="uq_return_items_return_order_item"),
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION enforce_return_inspection_exact_qty()
        RETURNS TRIGGER AS $$
        DECLARE
            v_return_id UUID;
            v_status VARCHAR(32);
            v_bad_count INTEGER;
        BEGIN
            IF TG_TABLE_NAME = 'return_requests' THEN
                v_return_id := NEW.id;
            ELSE
                v_return_id := NEW.return_id;
            END IF;

            SELECT status INTO v_status
            FROM return_requests
            WHERE id = v_return_id;

            IF NOT FOUND THEN
                RETURN NULL;
            END IF;

            IF v_status = 'INSPECTED' THEN
                SELECT COUNT(*) INTO v_bad_count
                FROM return_items
                WHERE return_id = v_return_id
                  AND (restockable_qty + damaged_qty + disposed_qty) <> received_qty;

                IF v_bad_count > 0 THEN
                    RAISE EXCEPTION
                        USING ERRCODE = '23514',
                              CONSTRAINT = 'ck_return_items_inspected_exact_received_qty',
                              MESSAGE = 'Inspected return items must satisfy '
                                        'restockable + damaged + disposed = received_qty';
                END IF;
            ELSE
                SELECT COUNT(*) INTO v_bad_count
                FROM return_items
                WHERE return_id = v_return_id
                  AND (restockable_qty + damaged_qty + disposed_qty) > 0;

                IF v_bad_count > 0 THEN
                    RAISE EXCEPTION
                        USING ERRCODE = '23514',
                              CONSTRAINT = 'ck_return_items_uninspected_zero_breakdown',
                              MESSAGE = 'Non-inspected returns must have zero '
                                        'restockable, damaged, and disposed quantities';
                END IF;
            END IF;

            RETURN NULL;
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        """
        CREATE CONSTRAINT TRIGGER trg_return_requests_inspection_exact
        AFTER INSERT OR UPDATE OF status ON return_requests
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW
        EXECUTE FUNCTION enforce_return_inspection_exact_qty();
        """
    )
    op.execute(
        """
        CREATE CONSTRAINT TRIGGER trg_return_items_inspection_exact
        AFTER INSERT OR UPDATE OF
            received_qty, restockable_qty, damaged_qty, disposed_qty, return_id
        ON return_items
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW
        EXECUTE FUNCTION enforce_return_inspection_exact_qty();
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_return_items_inspection_exact ON return_items;")
    op.execute("DROP TRIGGER IF EXISTS trg_return_requests_inspection_exact ON return_requests;")
    op.execute("DROP FUNCTION IF EXISTS enforce_return_inspection_exact_qty();")
    op.drop_table("return_items")
    op.drop_index("ix_return_requests_refund_request_id", table_name="return_requests")
    op.drop_index("ix_return_requests_status_created", table_name="return_requests")
    op.drop_index("ix_return_requests_order_created", table_name="return_requests")
    op.drop_table("return_requests")
    op.drop_table("refund_request_items")
    op.drop_index("ix_refund_requests_status_created", table_name="refund_requests")
    op.drop_index("ix_refund_requests_order_created", table_name="refund_requests")
    op.drop_table("refund_requests")

    op.drop_constraint("reason", "inventory_movements", type_="check")
    op.execute("DELETE FROM inventory_movements WHERE reason = 'RETURN_RESTOCK'")
    op.create_check_constraint(
        "reason",
        "inventory_movements",
        "reason IN ('RESTOCK', 'STOCK_TAKE', 'ORDER_COMMIT', 'ORDER_CANCEL', 'DAMAGE', 'EXPIRY')",
    )
