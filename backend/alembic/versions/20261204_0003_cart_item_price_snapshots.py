"""Add price, DRS deposit, tax-rate snapshot, and timestamp columns to cart_items.

Revision ID: 0003_cart_item_price_snapshots
Revises: 0002_rate_limit_events
Create Date: 2026-12-04 00:15:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_cart_item_price_snapshots"
down_revision: str | None = "0002_rate_limit_events"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "cart_items",
        sa.Column(
            "unit_price_snapshot_eur",
            sa.Numeric(precision=12, scale=2),
            server_default=sa.text("0.00"),
            nullable=False,
        ),
    )
    op.add_column(
        "cart_items",
        sa.Column(
            "deposit_snapshot_eur",
            sa.Numeric(precision=12, scale=2),
            server_default=sa.text("0.00"),
            nullable=False,
        ),
    )
    op.add_column(
        "cart_items",
        sa.Column(
            "tax_rate_snapshot",
            sa.Numeric(precision=5, scale=4),
            server_default=sa.text("0.0000"),
            nullable=False,
        ),
    )
    op.add_column(
        "cart_items",
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.add_column(
        "cart_items",
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_check_constraint(
        "unit_price_snapshot_eur",
        "cart_items",
        "unit_price_snapshot_eur >= 0",
    )
    op.create_check_constraint(
        "deposit_snapshot_eur",
        "cart_items",
        "deposit_snapshot_eur >= 0",
    )
    op.create_check_constraint(
        "tax_rate_snapshot",
        "cart_items",
        "tax_rate_snapshot >= 0 AND tax_rate_snapshot <= 1",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_cart_items_tax_rate_snapshot"),
        "cart_items",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_cart_items_deposit_snapshot_eur"),
        "cart_items",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_cart_items_unit_price_snapshot_eur"),
        "cart_items",
        type_="check",
    )
    op.drop_column("cart_items", "updated_at")
    op.drop_column("cart_items", "created_at")
    op.drop_column("cart_items", "tax_rate_snapshot")
    op.drop_column("cart_items", "deposit_snapshot_eur")
    op.drop_column("cart_items", "unit_price_snapshot_eur")
