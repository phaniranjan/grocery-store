from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.modules.notifications.models import (
    DeliveryAttemptStatus,
    NotificationCategory,
    NotificationChannel,
    NotificationStatus,
)


class DevicePlatform(StrEnum):
    """Supported mobile push platforms."""

    ANDROID = "ANDROID"
    IOS = "IOS"


class OutboxJobType(StrEnum):
    """Transactional outbox job categories processed by the background worker."""

    SEND_EMAIL = "SEND_EMAIL"
    EMAIL_PASSWORD_RESET = "EMAIL_PASSWORD_RESET"
    SEND_PUSH = "SEND_PUSH"
    RECOVER_STALE_PAYMENTS = "RECOVER_STALE_PAYMENTS"
    RECONCILE_STRIPE = "RECONCILE_STRIPE"


class OutboxJobStatus(StrEnum):
    """Outbox job lifecycle states matching outbox_jobs.status check constraint."""

    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    SENT = "SENT"
    DEAD_LETTER = "DEAD_LETTER"


class WorkerLifecycleState(StrEnum):
    """Background worker runtime lifecycle states."""

    STARTING = "STARTING"
    RUNNING = "RUNNING"
    DRAINING = "DRAINING"
    STOPPED = "STOPPED"
    ERROR = "ERROR"


class RegisterDeviceTokenRequest(BaseModel):
    """Request body for registering or refreshing an FCM device token."""

    platform: DevicePlatform
    fcm_token: str = Field(min_length=8, max_length=4096)

    @field_validator("fcm_token")
    @classmethod
    def validate_fcm_token(cls, value: str) -> str:
        """Strip whitespace and reject blank or control-character tokens."""
        stripped = value.strip()
        if len(stripped) < 8:
            raise ValueError("fcm_token must contain at least 8 non-whitespace characters.")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in stripped):
            raise ValueError("fcm_token must not contain control characters.")
        return stripped


class DeviceTokenResponse(BaseModel):
    """Public representation of a registered FCM device token."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    platform: DevicePlatform
    is_active: bool
    last_seen_at: datetime


class MarketingConsentHistoryItemResponse(BaseModel):
    """Immutable audit entry recording a customer's marketing consent change."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    consent_granted: bool
    source: str
    recorded_at: datetime


class NotificationPreferencesResponse(BaseModel):
    """Customer's separated transactional preference and marketing consent state."""

    customer_id: UUID
    transactional_email_enabled: bool
    marketing_email_consent: bool
    marketing_consent_granted_at: datetime | None = None
    marketing_consent_withdrawn_at: datetime | None = None
    marketing_consent_source: str | None = None
    push_notifications_supported: bool = False
    updated_at: datetime
    consent_history: list[MarketingConsentHistoryItemResponse] = Field(default_factory=list)


def _normalize_consent_source(raw: str | None, *, default: str = "NOTIFICATIONS_PAGE") -> str:
    if raw is None:
        return default
    cleaned = raw.strip().upper().replace(" ", "_")
    if not cleaned:
        return default
    allowed_chars = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
    if any(ch not in allowed_chars for ch in cleaned):
        raise ValueError(
            "consent_source may only contain alphanumeric, underscore, or hyphen chars."
        )
    return cleaned[:64]


class UpdateNotificationPreferencesRequest(BaseModel):
    """Partial update payload for a customer's email preferences and marketing consent."""

    transactional_email_enabled: bool | None = None
    marketing_email_consent: bool | None = None
    consent_source: str | None = Field(default=None, max_length=64)

    @field_validator("consent_source")
    @classmethod
    def validate_consent_source(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _normalize_consent_source(value)

    @model_validator(mode="after")
    def require_at_least_one_setting(self) -> "UpdateNotificationPreferencesRequest":
        if self.transactional_email_enabled is None and self.marketing_email_consent is None:
            raise ValueError("At least one notification preference field must be provided.")
        return self


class MarketingConsentActionRequest(BaseModel):
    """Explicit opt-in or withdrawal request for customer marketing emails."""

    consent_granted: bool
    source: str = Field(default="NOTIFICATIONS_PAGE", min_length=1, max_length=64)

    @field_validator("source")
    @classmethod
    def validate_source(cls, value: str) -> str:
        return _normalize_consent_source(value)


class CustomerNotificationItemResponse(BaseModel):
    """Sanitized customer-visible notification record (omits internal provider errors/PII)."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    category: NotificationCategory
    channel: NotificationChannel
    event_type: str
    order_id: UUID | None = None
    order_number: str | None = None
    subject: str
    summary: str
    status: NotificationStatus
    sent_at: datetime | None = None
    created_at: datetime


class CustomerNotificationHistoryResponse(BaseModel):
    """Paginated customer notification history."""

    items: list[CustomerNotificationItemResponse]
    total: int
    limit: int
    offset: int


class AdminNotificationAttemptResponse(BaseModel):
    """Operational view of one delivery attempt against an outbound notification."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    attempt_number: int
    provider_name: str
    status: DeliveryAttemptStatus
    error_message: str | None = None
    attempted_at: datetime


class AdminNotificationSummaryResponse(BaseModel):
    """Manager-facing summary row for notification monitoring and recovery."""

    id: UUID
    customer_id: UUID | None = None
    outbox_job_id: UUID | None = None
    category: NotificationCategory
    channel: NotificationChannel
    event_type: str
    order_id: UUID | None = None
    order_number: str | None = None
    recipient_domain: str | None = None
    subject: str
    status: NotificationStatus
    skip_reason: str | None = None
    attempts: int
    last_error: str | None = None
    sent_at: datetime | None = None
    failed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    can_retry: bool


class AdminNotificationDetailResponse(AdminNotificationSummaryResponse):
    """Full manager inspection payload including delivery attempts and outbox state."""

    summary: str
    delivery_attempts: list[AdminNotificationAttemptResponse] = Field(default_factory=list)
    outbox_status: OutboxJobStatus | None = None
    outbox_attempts: int | None = None
    outbox_max_attempts: int | None = None
    outbox_next_retry_at: datetime | None = None


class AdminNotificationListResponse(BaseModel):
    """Paginated operational notification list with status counts."""

    items: list[AdminNotificationSummaryResponse]
    total: int
    limit: int
    offset: int
    pending_count: int
    sent_count: int
    failed_count: int
    dead_letter_count: int
    skipped_count: int


class AdminNotificationRetryResponse(BaseModel):
    """Result returned when a Store Manager+ requeues a failed notification."""

    notification: AdminNotificationDetailResponse
    requeued: bool


@dataclass(frozen=True, slots=True)
class OutboxTickResult:
    """Summary counters produced by one outbox worker polling batch."""

    claimed: int = 0
    sent: int = 0
    retried: int = 0
    dead_lettered: int = 0
    skipped_stale_lock: int = 0


@dataclass(frozen=True, slots=True)
class OutboxReapResult:
    """Summary counters produced by one outbox lease-reaper sweep."""

    reclaimed_to_pending: int = 0
    moved_to_dead_letter: int = 0


@dataclass(frozen=True, slots=True)
class OutboxHealthMetrics:
    """Point-in-time outbox queue depth, oldest pending age, and stuck-lease metrics."""

    pending: int
    processing: int
    sent: int
    dead_letter: int
    stuck_processing: int
    oldest_pending_created_at: datetime | None = None
    oldest_pending_age_seconds: float | None = None
    last_success_at: datetime | None = None


class AdminWorkerHealthItemResponse(BaseModel):
    """Manager-facing operational heartbeat and staleness state for one worker instance."""

    worker_id: str
    worker_type: str
    status: str
    last_heartbeat_at: datetime
    heartbeat_age_seconds: float
    last_started_at: datetime
    last_success_at: datetime | None = None
    last_progress_at: datetime | None = None
    last_operation: str | None = None
    current_operation: str | None = None
    last_error: str | None = None
    consecutive_failures: int
    processed_count: int
    retry_count: int
    failed_count: int
    last_duration_ms: float | None = None
    is_stale: bool
    stale_reasons: list[str] = Field(default_factory=list)


class AdminWorkerHealthListResponse(BaseModel):
    """Aggregated operational health view across background worker replicas."""

    status: Literal["healthy", "degraded", "unhealthy"]
    stale_threshold_seconds: int
    repeated_failure_threshold: int
    active_worker_count: int
    stale_worker_count: int
    workers: list[AdminWorkerHealthItemResponse]


class AdminDeadLetterJobSummary(BaseModel):
    """Safe metadata summary of a dead-lettered outbox job without raw PII payloads."""

    id: UUID
    job_type: str
    attempts: int
    max_attempts: int
    dead_lettered_at: datetime | None = None
    last_error: str | None = None
    created_at: datetime


class AdminOutboxObservabilityResponse(BaseModel):
    """Manager-facing outbox queue health, aging, and worker failure metrics."""

    pending: int
    processing: int
    sent: int
    dead_letter: int
    stuck_processing: int
    oldest_pending_created_at: datetime | None = None
    oldest_pending_age_seconds: float | None = None
    last_success_at: datetime | None = None
    total_worker_retries: int
    total_worker_failures: int
    max_worker_consecutive_failures: int
    recent_dead_letter_jobs: list[AdminDeadLetterJobSummary] = Field(default_factory=list)
