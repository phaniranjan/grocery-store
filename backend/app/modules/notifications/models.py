from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import INET, JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class NotificationCategory(StrEnum):
    """Strict separation between transactional and marketing customer communications."""

    TRANSACTIONAL = "TRANSACTIONAL"
    MARKETING = "MARKETING"


class NotificationChannel(StrEnum):
    """Supported customer notification delivery channels."""

    EMAIL = "EMAIL"


class NotificationStatus(StrEnum):
    """Delivery lifecycle state for persisted notification records."""

    PENDING = "PENDING"
    SENT = "SENT"
    FAILED = "FAILED"
    DEAD_LETTER = "DEAD_LETTER"
    SKIPPED = "SKIPPED"


class DeliveryAttemptStatus(StrEnum):
    """Outcome of a single external provider dispatch attempt."""

    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"


class DeviceTokenModel(Base):
    """Registered FCM device token mapped to the device_tokens table."""

    __tablename__ = "device_tokens"
    __table_args__ = (CheckConstraint("platform IN ('ANDROID', 'IOS')", name="platform"),)

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    platform: Mapped[str] = mapped_column(String(16), nullable=False)
    fcm_token: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class OutboxJobModel(Base):
    """Transactional outbox record for asynchronous email/push delivery."""

    __tablename__ = "outbox_jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING', 'PROCESSING', 'SENT', 'DEAD_LETTER')",
            name="status",
        ),
        CheckConstraint("attempts >= 0", name="attempts"),
        CheckConstraint("max_attempts > 0", name="max_attempts"),
        Index(
            "ix_outbox_jobs_poll",
            "next_retry_at",
            postgresql_where=text("status = 'PENDING'"),
        ),
        Index(
            "ix_outbox_jobs_stuck",
            "lease_expires_at",
            postgresql_where=text("status = 'PROCESSING'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    job_type: Mapped[str] = mapped_column(String(64), nullable=False)
    dedupe_key: Mapped[str | None] = mapped_column(
        String(160), nullable=True, unique=True, default=None
    )
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="PENDING", server_default=text("'PENDING'")
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5, server_default=text("5")
    )
    next_retry_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    locked_by: Mapped[str | None] = mapped_column(String(100), nullable=True, default=None)
    locked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    dead_lettered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class CustomerNotificationPreferenceModel(Base):
    """Per-customer email notification preference and marketing consent state."""

    __tablename__ = "customer_notification_preferences"

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    customer_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("customer_profiles.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    transactional_email_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    marketing_email_consent: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    marketing_consent_granted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    marketing_consent_withdrawn_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    marketing_consent_source: Mapped[str | None] = mapped_column(
        String(64), nullable=True, default=None
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class MarketingConsentHistoryModel(Base):
    """Append-only historical log of customer marketing consent grants and withdrawals."""

    __tablename__ = "marketing_consent_history"
    __table_args__ = (
        Index(
            "ix_marketing_consent_history_customer_recorded",
            "customer_id",
            text("recorded_at DESC"),
        ),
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
    consent_granted: Mapped[bool] = mapped_column(Boolean, nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
    )
    ip_address: Mapped[str | None] = mapped_column(INET, nullable=True, default=None)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class NotificationModel(Base):
    """Persisted customer notification intent and delivery status."""

    __tablename__ = "notifications"
    __table_args__ = (
        CheckConstraint("category IN ('TRANSACTIONAL', 'MARKETING')", name="category"),
        CheckConstraint("channel IN ('EMAIL')", name="channel"),
        CheckConstraint(
            "status IN ('PENDING', 'SENT', 'FAILED', 'DEAD_LETTER', 'SKIPPED')",
            name="status",
        ),
        CheckConstraint("attempts >= 0", name="attempts"),
        Index(
            "ix_notifications_customer_created",
            "customer_id",
            text("created_at DESC"),
        ),
        Index(
            "ix_notifications_status_created",
            "status",
            text("created_at DESC"),
        ),
        Index("ix_notifications_order_id", "order_id"),
        Index("ix_notifications_outbox_job_id", "outbox_job_id"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    customer_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("customer_profiles.id", ondelete="CASCADE"),
        nullable=True,
        default=None,
    )
    user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
    )
    outbox_job_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("outbox_jobs.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
    )
    category: Mapped[str] = mapped_column(String(24), nullable=False)
    channel: Mapped[str] = mapped_column(
        String(16), nullable=False, default="EMAIL", server_default=text("'EMAIL'")
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    order_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
    )
    order_number: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    recipient_domain: Mapped[str | None] = mapped_column(String(120), nullable=True, default=None)
    subject: Mapped[str] = mapped_column(String(200), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="PENDING", server_default=text("'PENDING'")
    )
    skip_reason: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    failed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class NotificationDeliveryAttemptModel(Base):
    """Per-attempt audit record for outbound notification provider calls."""

    __tablename__ = "notification_delivery_attempts"
    __table_args__ = (
        CheckConstraint("attempt_number > 0", name="number"),
        CheckConstraint("status IN ('SUCCEEDED', 'FAILED', 'SKIPPED')", name="status"),
        Index(
            "ix_notification_delivery_attempts_notif_attempt",
            "notification_id",
            "attempt_number",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    notification_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("notifications.id", ondelete="CASCADE"),
        nullable=False,
    )
    outbox_job_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("outbox_jobs.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
    )
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    provider_name: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    attempted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class WorkerHeartbeatModel(Base):
    """PostgreSQL-backed operational heartbeat and progress snapshot per worker instance."""

    __tablename__ = "worker_heartbeats"
    __table_args__ = (
        CheckConstraint(
            "status IN ('STARTING', 'RUNNING', 'DRAINING', 'STOPPED', 'ERROR')",
            name="status",
        ),
        CheckConstraint("consecutive_failures >= 0", name="consecutive_failures"),
        CheckConstraint("processed_count >= 0", name="processed_count"),
        CheckConstraint("retry_count >= 0", name="retry_count"),
        CheckConstraint("failed_count >= 0", name="failed_count"),
        Index(
            "ix_worker_heartbeats_type_heartbeat",
            "worker_type",
            "last_heartbeat_at",
        ),
    )

    worker_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    worker_type: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    current_operation: Mapped[str | None] = mapped_column(String(128), nullable=True, default=None)
    last_heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_success_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    last_progress_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    last_operation: Mapped[str | None] = mapped_column(String(128), nullable=True, default=None)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    consecutive_failures: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    processed_count: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    retry_count: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    failed_count: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    last_duration_ms: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
