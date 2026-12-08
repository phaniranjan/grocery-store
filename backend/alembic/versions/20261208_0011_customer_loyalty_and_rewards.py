"""Add customer loyalty configuration, accounts, immutable transactions, and order fields.

Revision ID: 0011_loyalty_and_rewards
Revises: 0010_refund_requests_and_returns
Create Date: 2026-12-08 00:15:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011_loyalty_and_rewards"
down_revision: str | None = "0010_refund_requests_and_returns"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "orders",
        sa.Column(
            "loyalty_points_redeemed",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
    )
    op.add_column(
        "orders",
        sa.Column(
            "loyalty_discount_amount",
            sa.Numeric(precision=12, scale=2),
            server_default=sa.text("0.00"),
            nullable=False,
        ),
    )
    op.create_check_constraint(
        "loyalty_points_redeemed",
        "orders",
        "loyalty_points_redeemed >= 0",
    )
    op.create_check_constraint(
        "loyalty_discount_amount",
        "orders",
        "loyalty_discount_amount >= 0",
    )

    op.create_table(
        "loyalty_program_configs",
        sa.Column(
            "id",
            sa.SmallInteger(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column(
            "is_enabled",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "earn_points_per_eur",
            sa.Numeric(precision=8, scale=2),
            server_default=sa.text("1.00"),
            nullable=False,
        ),
        sa.Column(
            "redeem_points_per_eur",
            sa.Integer(),
            server_default=sa.text("100"),
            nullable=False,
        ),
        sa.Column(
            "min_redeem_points",
            sa.Integer(),
            server_default=sa.text("100"),
            nullable=False,
        ),
        sa.Column(
            "max_redeem_pct_of_merchandise",
            sa.Integer(),
            server_default=sa.text("50"),
            nullable=False,
        ),
        sa.Column("updated_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("id = 1", name=op.f("ck_loyalty_program_configs_singleton")),
        sa.CheckConstraint(
            "earn_points_per_eur >= 0",
            name=op.f("ck_loyalty_program_configs_earn_points_per_eur"),
        ),
        sa.CheckConstraint(
            "redeem_points_per_eur > 0",
            name=op.f("ck_loyalty_program_configs_redeem_points_per_eur"),
        ),
        sa.CheckConstraint(
            "min_redeem_points >= 0",
            name=op.f("ck_loyalty_program_configs_min_redeem_points"),
        ),
        sa.CheckConstraint(
            "max_redeem_pct_of_merchandise >= 1 AND max_redeem_pct_of_merchandise <= 100",
            name=op.f("ck_loyalty_program_configs_max_redeem_pct"),
        ),
        sa.ForeignKeyConstraint(
            ["updated_by_user_id"],
            ["users.id"],
            name=op.f("fk_loyalty_program_configs_updated_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_loyalty_program_configs")),
    )

    op.execute(
        """
        INSERT INTO loyalty_program_configs (
            id,
            is_enabled,
            earn_points_per_eur,
            redeem_points_per_eur,
            min_redeem_points,
            max_redeem_pct_of_merchandise
        )
        VALUES (1, TRUE, 1.00, 100, 100, 50)
        ON CONFLICT (id) DO NOTHING;
        """
    )

    op.create_table(
        "loyalty_accounts",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("customer_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "points_balance",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "lifetime_points_earned",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "lifetime_points_redeemed",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "version",
            sa.Integer(),
            server_default=sa.text("1"),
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
        sa.CheckConstraint(
            "lifetime_points_earned >= 0",
            name=op.f("ck_loyalty_accounts_lifetime_points_earned"),
        ),
        sa.CheckConstraint(
            "lifetime_points_redeemed >= 0",
            name=op.f("ck_loyalty_accounts_lifetime_points_redeemed"),
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_loyalty_accounts_version")),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customer_profiles.id"],
            name=op.f("fk_loyalty_accounts_customer_id_customer_profiles"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_loyalty_accounts")),
        sa.UniqueConstraint("customer_id", name="uq_loyalty_accounts_customer_id"),
    )

    op.create_table(
        "loyalty_transactions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("account_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("customer_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("transaction_type", sa.String(length=32), nullable=False),
        sa.Column("points_delta", sa.Integer(), nullable=False),
        sa.Column("balance_after", sa.Integer(), nullable=False),
        sa.Column("qualifying_amount_eur", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("refund_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("actor_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("reason", sa.String(length=300), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "transaction_type IN ('EARN', 'REDEEM', 'REDEEM_RESTORE', "
            "'EARN_REVERSAL', 'ADMIN_ADJUSTMENT')",
            name=op.f("ck_loyalty_transactions_transaction_type"),
        ),
        sa.CheckConstraint("points_delta <> 0", name=op.f("ck_loyalty_transactions_nonzero_delta")),
        sa.CheckConstraint(
            "(transaction_type <> 'EARN' OR points_delta > 0) "
            "AND (transaction_type <> 'REDEEM' OR points_delta < 0) "
            "AND (transaction_type <> 'REDEEM_RESTORE' OR points_delta > 0) "
            "AND (transaction_type <> 'EARN_REVERSAL' OR points_delta < 0)",
            name=op.f("ck_loyalty_transactions_type_sign"),
        ),
        sa.CheckConstraint(
            "qualifying_amount_eur IS NULL OR qualifying_amount_eur >= 0",
            name=op.f("ck_loyalty_transactions_qualifying_amount_eur"),
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["loyalty_accounts.id"],
            name=op.f("fk_loyalty_transactions_account_id_loyalty_accounts"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["users.id"],
            name=op.f("fk_loyalty_transactions_actor_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customer_profiles.id"],
            name=op.f("fk_loyalty_transactions_customer_id_customer_profiles"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name=op.f("fk_loyalty_transactions_order_id_orders"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["refund_id"],
            ["refunds.id"],
            name=op.f("fk_loyalty_transactions_refund_id_refunds"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_loyalty_transactions")),
    )
    op.create_index(
        "ix_loyalty_transactions_customer_created",
        "loyalty_transactions",
        ["customer_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "ix_loyalty_transactions_order_id",
        "loyalty_transactions",
        ["order_id"],
    )
    op.create_index(
        "uq_loyalty_txn_order_earn",
        "loyalty_transactions",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("transaction_type = 'EARN' AND order_id IS NOT NULL"),
    )
    op.create_index(
        "uq_loyalty_txn_order_redeem",
        "loyalty_transactions",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("transaction_type = 'REDEEM' AND order_id IS NOT NULL"),
    )
    op.create_index(
        "uq_loyalty_txn_order_redeem_restore",
        "loyalty_transactions",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("transaction_type = 'REDEEM_RESTORE' AND order_id IS NOT NULL"),
    )
    op.create_index(
        "uq_loyalty_txn_refund_earn_reversal",
        "loyalty_transactions",
        ["refund_id"],
        unique=True,
        postgresql_where=sa.text("transaction_type = 'EARN_REVERSAL' AND refund_id IS NOT NULL"),
    )
    op.create_index(
        "uq_loyalty_txn_admin_idem",
        "loyalty_transactions",
        ["customer_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text(
            "transaction_type = 'ADMIN_ADJUSTMENT' AND idempotency_key IS NOT NULL"
        ),
    )

    op.execute(
        """
        CREATE FUNCTION prevent_loyalty_transactions_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            RAISE EXCEPTION 'loyalty_transactions is append-only; % is prohibited', TG_OP;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_loyalty_transactions_immutable
        BEFORE UPDATE OR DELETE ON loyalty_transactions
        FOR EACH ROW
        EXECUTE FUNCTION prevent_loyalty_transactions_mutation();
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_loyalty_transactions_immutable ON loyalty_transactions;")
    op.execute("DROP FUNCTION IF EXISTS prevent_loyalty_transactions_mutation();")

    op.drop_index("uq_loyalty_txn_admin_idem", table_name="loyalty_transactions")
    op.drop_index("uq_loyalty_txn_refund_earn_reversal", table_name="loyalty_transactions")
    op.drop_index("uq_loyalty_txn_order_redeem_restore", table_name="loyalty_transactions")
    op.drop_index("uq_loyalty_txn_order_redeem", table_name="loyalty_transactions")
    op.drop_index("uq_loyalty_txn_order_earn", table_name="loyalty_transactions")
    op.drop_index("ix_loyalty_transactions_order_id", table_name="loyalty_transactions")
    op.drop_index("ix_loyalty_transactions_customer_created", table_name="loyalty_transactions")
    op.drop_table("loyalty_transactions")

    op.drop_table("loyalty_accounts")
    op.drop_table("loyalty_program_configs")

    op.drop_constraint("loyalty_discount_amount", "orders", type_="check")
    op.drop_constraint("loyalty_points_redeemed", "orders", type_="check")
    op.drop_column("orders", "loyalty_discount_amount")
    op.drop_column("orders", "loyalty_points_redeemed")
