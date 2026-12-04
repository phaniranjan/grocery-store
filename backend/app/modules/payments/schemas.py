from uuid import UUID

from pydantic import BaseModel, ConfigDict


class StripeWebhookAckResponse(BaseModel):
    """Standard acknowledgement returned to Stripe webhook deliveries."""

    model_config = ConfigDict(extra="forbid")

    received: bool = True
    event_id: str
    event_type: str
    outcome: str
    order_id: UUID | None = None


class StalePaymentRecoverySummary(BaseModel):
    """Structured telemetry summary produced by one RECOVER_STALE_PAYMENTS sweep."""

    model_config = ConfigDict(extra="forbid")

    scanned: int = 0
    confirmed: int = 0
    expired_released: int = 0
    auto_refunded: int = 0
    preserved_uncertain: int = 0
    preserved_unexpired: int = 0
    cleaned_idempotency_keys: int = 0
    reconciled_pending_refunds: int = 0
    failed_pending_refunds: int = 0
