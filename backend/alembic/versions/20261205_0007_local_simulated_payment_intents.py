"""Add local_simulated_payment_intents table for durable local payment simulation.

Revision ID: 0007_local_sim_intents
Revises: 0006_reconcile_metadata
Create Date: 2026-12-05 07:45:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007_local_sim_intents"
down_revision: str | None = "0006_reconcile_metadata"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "local_simulated_payment_intents",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("payment_intent_id", sa.String(length=128), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("amount_cents", sa.Integer(), nullable=False),
        sa.Column("amount_received_cents", sa.Integer(), nullable=True),
        sa.Column(
            "currency",
            sa.CHAR(length=3),
            server_default=sa.text("'EUR'"),
            nullable=False,
        ),
        sa.Column("client_secret", sa.String(length=255), nullable=False),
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
            "amount_cents >= 0",
            name="ck_local_simulated_payment_intents_amount_cents",
        ),
        sa.CheckConstraint(
            "amount_received_cents IS NULL OR amount_received_cents >= 0",
            name="ck_local_simulated_payment_intents_amount_received_cents",
        ),
        sa.CheckConstraint(
            "currency = 'EUR'",
            name="ck_local_simulated_payment_intents_currency",
        ),
        sa.CheckConstraint(
            "status IN ('requires_payment_method', 'requires_action', 'processing', "
            "'requires_capture', 'succeeded', 'canceled')",
            name="ck_local_simulated_payment_intents_status",
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_local_simulated_payment_intents_order_id_orders",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_local_simulated_payment_intents"),
        sa.UniqueConstraint(
            "payment_intent_id",
            name="uq_local_sim_pi_payment_intent_id",
        ),
        sa.UniqueConstraint("order_id", name="uq_local_sim_pi_order_id"),
    )


def downgrade() -> None:
    op.drop_table("local_simulated_payment_intents")
