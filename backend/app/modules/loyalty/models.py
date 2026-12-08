from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class LoyaltyTransactionType(StrEnum):
    """Immutable ledger entry types recorded on loyalty_transactions."""

    EARN = "EARN"
    REDEEM = "REDEEM"
    REDEEM_RESTORE = "REDEEM_RESTORE"
    EARN_REVERSAL = "EARN_REVERSAL"
    ADMIN_ADJUSTMENT = "ADMIN_ADJUSTMENT"


class LoyaltyConfigModel(Base):
    """Singleton configurable earn/redeem rules mapped to loyalty_program_configs."""

    __tablename__ = "loyalty_program_configs"
    __table_args__ = (
        CheckConstraint("id = 1", name="singleton"),
        CheckConstraint("earn_points_per_eur >= 0", name="earn_points_per_eur"),
        CheckConstraint("redeem_points_per_eur > 0", name="redeem_points_per_eur"),
        CheckConstraint("min_redeem_points >= 0", name="min_redeem_points"),
        CheckConstraint(
            "max_redeem_pct_of_merchandise >= 1 AND max_redeem_pct_of_merchandise <= 100",
            name="max_redeem_pct",
        ),
    )

    id: Mapped[int] = mapped_column(
        SmallInteger,
        primary_key=True,
        default=1,
        server_default=text("1"),
    )
    is_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )
    earn_points_per_eur: Mapped[Decimal] = mapped_column(
        Numeric(8, 2),
        nullable=False,
        default=Decimal("1.00"),
        server_default=text("1.00"),
    )
    redeem_points_per_eur: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=100,
        server_default=text("100"),
    )
    min_redeem_points: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=100,
        server_default=text("100"),
    )
    max_redeem_pct_of_merchandise: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=50,
        server_default=text("50"),
    )
    updated_by_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class LoyaltyAccountModel(Base):
    """Per-customer loyalty wallet mapped to loyalty_accounts."""

    __tablename__ = "loyalty_accounts"
    __table_args__ = (
        UniqueConstraint("customer_id", name="uq_loyalty_accounts_customer_id"),
        CheckConstraint("lifetime_points_earned >= 0", name="lifetime_points_earned"),
        CheckConstraint("lifetime_points_redeemed >= 0", name="lifetime_points_redeemed"),
        CheckConstraint("version >= 1", name="version"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    customer_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("customer_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    points_balance: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    lifetime_points_earned: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    lifetime_points_redeemed: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default=text("1"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class LoyaltyTransactionModel(Base):
    """Append-only loyalty points ledger mapped to loyalty_transactions."""

    __tablename__ = "loyalty_transactions"
    __table_args__ = (
        CheckConstraint(
            "transaction_type IN ('EARN', 'REDEEM', 'REDEEM_RESTORE', "
            "'EARN_REVERSAL', 'ADMIN_ADJUSTMENT')",
            name="transaction_type",
        ),
        CheckConstraint("points_delta <> 0", name="nonzero_delta"),
        CheckConstraint(
            "(transaction_type <> 'EARN' OR points_delta > 0) "
            "AND (transaction_type <> 'REDEEM' OR points_delta < 0) "
            "AND (transaction_type <> 'REDEEM_RESTORE' OR points_delta > 0) "
            "AND (transaction_type <> 'EARN_REVERSAL' OR points_delta < 0)",
            name="type_sign",
        ),
        CheckConstraint(
            "qualifying_amount_eur IS NULL OR qualifying_amount_eur >= 0",
            name="qualifying_amount_eur",
        ),
        Index("ix_loyalty_transactions_customer_created", "customer_id", text("created_at DESC")),
        Index("ix_loyalty_transactions_order_id", "order_id"),
        Index(
            "uq_loyalty_txn_order_earn",
            "order_id",
            unique=True,
            postgresql_where=text("transaction_type = 'EARN' AND order_id IS NOT NULL"),
        ),
        Index(
            "uq_loyalty_txn_order_redeem",
            "order_id",
            unique=True,
            postgresql_where=text("transaction_type = 'REDEEM' AND order_id IS NOT NULL"),
        ),
        Index(
            "uq_loyalty_txn_order_redeem_restore",
            "order_id",
            unique=True,
            postgresql_where=text("transaction_type = 'REDEEM_RESTORE' AND order_id IS NOT NULL"),
        ),
        Index(
            "uq_loyalty_txn_refund_earn_reversal",
            "refund_id",
            unique=True,
            postgresql_where=text("transaction_type = 'EARN_REVERSAL' AND refund_id IS NOT NULL"),
        ),
        Index(
            "uq_loyalty_txn_admin_idem",
            "customer_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text(
                "transaction_type = 'ADMIN_ADJUSTMENT' AND idempotency_key IS NOT NULL"
            ),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    account_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("loyalty_accounts.id", ondelete="RESTRICT"),
        nullable=False,
    )
    customer_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("customer_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    transaction_type: Mapped[str] = mapped_column(String(32), nullable=False)
    points_delta: Mapped[int] = mapped_column(Integer, nullable=False)
    balance_after: Mapped[int] = mapped_column(Integer, nullable=False)
    qualifying_amount_eur: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 2),
        nullable=True,
        default=None,
    )
    order_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="RESTRICT"),
        nullable=True,
        default=None,
    )
    refund_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("refunds.id", ondelete="RESTRICT"),
        nullable=True,
        default=None,
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True, default=None)
    actor_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
    )
    reason: Mapped[str] = mapped_column(String(300), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
