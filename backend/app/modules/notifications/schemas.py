from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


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
    """Point-in-time outbox queue depth and stuck-lease metrics."""

    pending: int
    processing: int
    sent: int
    dead_letter: int
    stuck_processing: int
