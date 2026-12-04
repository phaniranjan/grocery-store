"""Add claim lease columns and pending-lease index to refunds.

Revision ID: 0004_refund_claim_lease
Revises: 0003_cart_item_price_snapshots
Create Date: 2026-12-04 17:45:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_refund_claim_lease"
down_revision: str | None = "0003_cart_item_price_snapshots"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "refunds",
        sa.Column("locked_by", sa.String(length=100), nullable=True),
    )
    op.add_column(
        "refunds",
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_refunds_pending_lease",
        "refunds",
        ["lease_expires_at"],
        unique=False,
        postgresql_where=sa.text("status = 'PENDING'"),
    )


def downgrade() -> None:
    op.drop_index("ix_refunds_pending_lease", table_name="refunds")
    op.drop_column("refunds", "lease_expires_at")
    op.drop_column("refunds", "locked_by")
