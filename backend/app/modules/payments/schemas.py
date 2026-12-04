from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.money import ZERO_EUR, quantize_eur, to_decimal
from app.modules.payments.models import PaymentStatus, RefundStatus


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


class AdminManualRefundRequest(BaseModel):
    """Request payload for issuing a manual full or partial Stripe refund."""

    model_config = ConfigDict(extra="forbid")

    amount: Decimal | None = Field(
        default=None,
        description=(
            "Optional EUR amount to refund (defaults to full remaining refundable balance)."
        ),
    )
    reason: str = Field(min_length=3, max_length=200)

    @field_validator("amount", mode="before")
    @classmethod
    def validate_amount(cls, value: object) -> Decimal | None:
        """Strictly parse finite EUR Decimal amounts up to 2 decimal places (> 0.00)."""
        if value is None:
            return None
        if isinstance(value, bool | float):
            raise ValueError(
                "amount must be passed as a decimal string or integer, not bool/float."
            )
        if not isinstance(value, Decimal | int | str):
            raise ValueError("amount must be a valid decimal string.")
        dec = to_decimal(value)
        quantized = quantize_eur(dec)
        if dec != quantized:
            raise ValueError("amount cannot have more than 2 decimal places.")
        if quantized <= ZERO_EUR:
            raise ValueError("amount must be greater than 0.00 EUR.")
        return quantized

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, value: str) -> str:
        """Trim reason text and reject blank values."""
        stripped = value.strip()
        if len(stripped) < 3:
            raise ValueError("reason must contain at least 3 non-whitespace characters.")
        return stripped


class AdminManualRefundResponse(BaseModel):
    """Result returned after executing or replaying an admin manual refund."""

    model_config = ConfigDict(extra="forbid")

    refund_id: UUID
    order_id: UUID
    payment_id: UUID
    stripe_refund_id: str | None
    amount: Decimal
    reason: str
    status: RefundStatus
    payment_status: PaymentStatus
    amount_captured: Decimal
    amount_refunded: Decimal
    remaining_refundable_amount: Decimal
    initiated_by_user_id: UUID | None
    created_at: datetime


class ReconciliationRunResponse(BaseModel):
    """Persisted Stripe vs. ledger reconciliation run details."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    period_start: datetime
    period_end: datetime
    stripe_net_eur: Decimal
    ledger_net_eur: Decimal
    discrepancy_count: int
    discrepancies: list[dict[str, object]]
    summary: dict[str, object]
    status: str
    started_at: datetime | None
    completed_at: datetime | None
    error_message: str | None
    created_at: datetime


class ReconciliationRunListResponse(BaseModel):
    """Paginated list of Stripe reconciliation runs."""

    model_config = ConfigDict(extra="forbid")

    items: list[ReconciliationRunResponse]
    total: int
    limit: int
    offset: int
