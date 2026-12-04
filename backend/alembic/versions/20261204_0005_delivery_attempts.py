"""Add delivery_attempts table for per-attempt home delivery history.

Revision ID: 0005_delivery_attempts
Revises: 0004_refund_claim_lease
Create Date: 2026-12-04 18:20:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_delivery_attempts"
down_revision: str | None = "0004_refund_claim_lease"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "delivery_attempts",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("driver_name", sa.String(length=120), nullable=False),
        sa.Column("outcome", sa.String(length=32), nullable=False),
        sa.Column("failure_reason", sa.String(length=300), nullable=True),
        sa.Column("dispatched_by_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("completed_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("attempt_number > 0", name="ck_delivery_attempts_attempt_number"),
        sa.CheckConstraint(
            "outcome IN ('OUT_FOR_DELIVERY', 'DELIVERED', 'FAILED')",
            name="ck_delivery_attempts_outcome",
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_delivery_attempts_order_id_orders",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["dispatched_by_user_id"],
            ["users.id"],
            name="fk_delivery_attempts_dispatched_by_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["completed_by_user_id"],
            ["users.id"],
            name="fk_delivery_attempts_completed_by_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_delivery_attempts"),
        sa.UniqueConstraint(
            "order_id",
            "attempt_number",
            name="uq_delivery_attempts_order_attempt",
        ),
    )
    op.create_index(
        "ix_delivery_attempts_order_id",
        "delivery_attempts",
        ["order_id", "attempt_number"],
        unique=False,
    )
    op.create_index(
        "uq_delivery_attempts_active_order",
        "delivery_attempts",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("outcome = 'OUT_FOR_DELIVERY'"),
    )


def downgrade() -> None:
    op.drop_index("uq_delivery_attempts_active_order", table_name="delivery_attempts")
    op.drop_index("ix_delivery_attempts_order_id", table_name="delivery_attempts")
    op.drop_table("delivery_attempts")
