from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    CHAR,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class PaymentStatus(StrEnum):
    """Payment lifecycle statuses mapped to payments.status."""

    REQUIRES_PAYMENT = "REQUIRES_PAYMENT"
    AUTHORIZED = "AUTHORIZED"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    PARTIALLY_REFUNDED = "PARTIALLY_REFUNDED"
    REFUNDED = "REFUNDED"


class PaymentModel(Base):
    """Order payment intent record mapped to the payments table."""

    __tablename__ = "payments"
    __table_args__ = (
        UniqueConstraint("order_id", name="uq_payments_order_id"),
        UniqueConstraint("stripe_payment_intent_id", name="uq_payments_stripe_payment_intent_id"),
        CheckConstraint(
            "status IN ('REQUIRES_PAYMENT', 'AUTHORIZED', 'SUCCEEDED', "
            "'FAILED', 'CANCELLED', 'PARTIALLY_REFUNDED', 'REFUNDED')",
            name="status",
        ),
        CheckConstraint("amount_authorized >= 0", name="amount_authorized"),
        CheckConstraint("amount_captured >= 0", name="amount_captured"),
        CheckConstraint(
            "amount_refunded >= 0 AND amount_refunded <= amount_captured",
            name="amount_refunded",
        ),
        CheckConstraint("currency = 'EUR'", name="currency"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    order_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="RESTRICT"),
        nullable=False,
    )
    stripe_payment_intent_id: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=PaymentStatus.REQUIRES_PAYMENT.value,
    )
    amount_authorized: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    amount_captured: Mapped[Decimal] = mapped_column(
        Numeric(12, 2),
        nullable=False,
        default=Decimal("0.00"),
        server_default=text("0.00"),
    )
    amount_refunded: Mapped[Decimal] = mapped_column(
        Numeric(12, 2),
        nullable=False,
        default=Decimal("0.00"),
        server_default=text("0.00"),
    )
    currency: Mapped[str] = mapped_column(
        CHAR(3),
        nullable=False,
        default="EUR",
        server_default=text("'EUR'"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class RefundStatus(StrEnum):
    """Refund lifecycle statuses mapped to refunds.status."""

    PENDING = "PENDING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


class RefundModel(Base):
    """Stripe refund ledger record mapped to the refunds table."""

    __tablename__ = "refunds"
    __table_args__ = (
        UniqueConstraint("stripe_refund_id", name="uq_refunds_stripe_refund_id"),
        CheckConstraint("amount > 0", name="amount"),
        CheckConstraint(
            "status IN ('PENDING', 'SUCCEEDED', 'FAILED')",
            name="status",
        ),
        Index(
            "ix_refunds_pending_lease",
            "lease_expires_at",
            postgresql_where=text("status = 'PENDING'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    payment_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("payments.id", ondelete="RESTRICT"),
        nullable=False,
    )
    order_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="RESTRICT"),
        nullable=False,
    )
    stripe_refund_id: Mapped[str | None] = mapped_column(String(128), nullable=True, default=None)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    reason: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=RefundStatus.PENDING.value,
    )
    initiated_by_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
        default=None,
    )
    locked_by: Mapped[str | None] = mapped_column(String(100), nullable=True, default=None)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class WebhookEventStatus(StrEnum):
    """Webhook event deduplication states mapped to webhook_events.status."""

    RECEIVED = "RECEIVED"
    PROCESSED = "PROCESSED"
    FAILED = "FAILED"


class WebhookEventModel(Base):
    """Idempotent Stripe webhook receipt log mapped to the webhook_events table."""

    __tablename__ = "webhook_events"
    __table_args__ = (
        UniqueConstraint("stripe_event_id", name="uq_webhook_events_stripe_event_id"),
        CheckConstraint(
            "status IN ('RECEIVED', 'PROCESSED', 'FAILED')",
            name="status",
        ),
        CheckConstraint(
            "(status = 'PROCESSED' AND processed_at IS NOT NULL) OR (status <> 'PROCESSED')",
            name="processed_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    stripe_event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    payload_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=WebhookEventStatus.RECEIVED.value,
        server_default=text("'RECEIVED'"),
    )
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )


class ReconciliationRunStatus(StrEnum):
    """Lifecycle states for daily Stripe reconciliation runs."""

    RUNNING = "RUNNING"
    MATCHED = "MATCHED"
    MISMATCH_FOUND = "MISMATCH_FOUND"
    FAILED = "FAILED"


class ReconciliationRunModel(Base):
    """Persisted Stripe vs. ledger reconciliation run mapped to reconciliation_runs."""

    __tablename__ = "reconciliation_runs"
    __table_args__ = (
        UniqueConstraint(
            "period_start",
            "period_end",
            name="uq_reconciliation_runs_period_window",
        ),
        CheckConstraint(
            "status IN ('RUNNING', 'MATCHED', 'MISMATCH_FOUND', 'FAILED')",
            name="status",
        ),
        Index("ix_reconciliation_runs_period_start", "period_start"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    stripe_net_eur: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    ledger_net_eur: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    discrepancy_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    discrepancies_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    summary_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    locked_by: Mapped[str | None] = mapped_column(String(100), nullable=True, default=None)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class LocalSimulatedPaymentIntentModel(Base):
    """Durable local-only simulated PaymentIntent state for APP_ENV='local'."""

    __tablename__ = "local_simulated_payment_intents"
    __table_args__ = (
        UniqueConstraint(
            "payment_intent_id",
            name="uq_local_sim_pi_payment_intent_id",
        ),
        UniqueConstraint("order_id", name="uq_local_sim_pi_order_id"),
        CheckConstraint("amount_cents >= 0", name="amount_cents"),
        CheckConstraint(
            "amount_received_cents IS NULL OR amount_received_cents >= 0",
            name="amount_received_cents",
        ),
        CheckConstraint("currency = 'EUR'", name="currency"),
        CheckConstraint(
            "status IN ('requires_payment_method', 'requires_action', 'processing', "
            "'requires_capture', 'succeeded', 'canceled')",
            name="status",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    payment_intent_id: Mapped[str] = mapped_column(String(128), nullable=False)
    order_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    amount_received_cents: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    currency: Mapped[str] = mapped_column(
        CHAR(3),
        nullable=False,
        default="EUR",
        server_default=text("'EUR'"),
    )
    client_secret: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
