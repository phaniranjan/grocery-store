from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.money import ZERO_EUR, quantize_eur, to_decimal
from app.modules.catalogue.models import PricingUnit
from app.modules.payments.models import PaymentStatus, RefundStatus
from app.modules.returns_refunds.models import (
    RefundReasonCode,
    RefundRequestStatus,
    ReturnMethod,
    ReturnStatus,
)

_QTY_SCALE = Decimal("0.001")
_ZERO_QTY = Decimal("0.000")
_MAX_QTY = Decimal("9999999.999")


def _clean_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _clean_required_text(value: str, *, field_name: str, min_len: int = 3) -> str:
    stripped = value.strip()
    if len(stripped) < min_len:
        raise ValueError(f"{field_name} must contain at least {min_len} non-whitespace characters.")
    return stripped


def _parse_strict_eur(
    value: object, *, field_name: str, allow_none: bool = False
) -> Decimal | None:
    if value is None:
        if allow_none:
            return None
        raise ValueError(f"{field_name} is required.")
    if isinstance(value, bool | float):
        raise ValueError(
            f"{field_name} must be passed as a decimal string or integer, not bool/float."
        )
    if not isinstance(value, Decimal | int | str):
        raise ValueError(f"{field_name} must be a valid decimal string.")
    dec = to_decimal(value)
    quantized = quantize_eur(dec)
    if dec != quantized:
        raise ValueError(f"{field_name} cannot have more than 2 decimal places.")
    if quantized <= ZERO_EUR:
        raise ValueError(f"{field_name} must be greater than 0.00 EUR.")
    return quantized


def _parse_strict_qty(value: object, *, field_name: str, allow_zero: bool = False) -> Decimal:
    if isinstance(value, bool | float):
        raise ValueError(
            f"{field_name} must be passed as a decimal string or integer, not bool/float."
        )
    if not isinstance(value, Decimal | int | str):
        raise ValueError(f"{field_name} must be a valid decimal quantity.")
    dec = to_decimal(value)
    quantized = dec.quantize(_QTY_SCALE)
    if dec != quantized:
        raise ValueError(f"{field_name} cannot have more than 3 decimal places.")
    if allow_zero:
        if quantized < _ZERO_QTY or quantized > _MAX_QTY:
            raise ValueError(f"{field_name} must be between 0 and {_MAX_QTY}.")
    elif quantized <= _ZERO_QTY or quantized > _MAX_QTY:
        raise ValueError(f"{field_name} must be greater than 0 and at most {_MAX_QTY}.")
    return quantized


class RefundRequestItemInput(BaseModel):
    """Line item allocation included in a customer or store refund request."""

    model_config = ConfigDict(extra="forbid")

    order_item_id: UUID
    requested_qty: Decimal
    requested_amount: Decimal
    reason: str | None = Field(default=None, max_length=200)

    @field_validator("requested_qty", mode="before")
    @classmethod
    def _validate_qty(cls, value: object) -> Decimal:
        return _parse_strict_qty(value, field_name="requested_qty", allow_zero=False)

    @field_validator("requested_amount", mode="before")
    @classmethod
    def _validate_amount(cls, value: object) -> Decimal:
        parsed = _parse_strict_eur(value, field_name="requested_amount", allow_none=False)
        assert parsed is not None
        return parsed

    @field_validator("reason", mode="before")
    @classmethod
    def _validate_reason(cls, value: str | None) -> str | None:
        return _clean_optional_text(value)


class RefundRequestCreateRequest(BaseModel):
    """Customer payload to submit a refund request on a delivered or collected order."""

    model_config = ConfigDict(extra="forbid")

    reason_code: RefundReasonCode
    reason: str = Field(min_length=3, max_length=300)
    requires_return: bool = False
    requested_amount: Decimal | None = None
    return_id: UUID | None = None
    items: list[RefundRequestItemInput] = Field(default_factory=list, max_length=100)

    @field_validator("reason")
    @classmethod
    def _validate_reason(cls, value: str) -> str:
        return _clean_required_text(value, field_name="reason")

    @field_validator("requested_amount", mode="before")
    @classmethod
    def _validate_amount(cls, value: object) -> Decimal | None:
        return _parse_strict_eur(value, field_name="requested_amount", allow_none=True)

    @model_validator(mode="after")
    def _ensure_amount_or_items(self) -> "RefundRequestCreateRequest":
        if not self.items and self.requested_amount is None:
            raise ValueError("Provide either requested_amount or itemized items.")
        seen: set[UUID] = set()
        for item in self.items:
            if item.order_item_id in seen:
                raise ValueError("Duplicate order_item_id in refund request items.")
            seen.add(item.order_item_id)
        if self.items and self.requested_amount is not None:
            items_sum = quantize_eur(sum((item.requested_amount for item in self.items), ZERO_EUR))
            if items_sum != quantize_eur(self.requested_amount):
                raise ValueError(
                    "requested_amount must equal the sum of itemized requested_amount values."
                )
        return self


class RefundRequestReviewRequest(BaseModel):
    """Manager payload to move a request UNDER_REVIEW and optionally require return."""

    model_config = ConfigDict(extra="forbid")

    requires_return: bool | None = None
    resolution_note: str | None = Field(default=None, max_length=300)

    @field_validator("resolution_note", mode="before")
    @classmethod
    def _clean_note(cls, value: str | None) -> str | None:
        return _clean_optional_text(value)


class RefundRequestApproveRequest(BaseModel):
    """Manager payload to approve a refund request and trigger recoverable Stripe refund."""

    model_config = ConfigDict(extra="forbid")

    approved_amount: Decimal | None = None
    resolution_note: str | None = Field(default=None, max_length=300)

    @field_validator("approved_amount", mode="before")
    @classmethod
    def _validate_amount(cls, value: object) -> Decimal | None:
        return _parse_strict_eur(value, field_name="approved_amount", allow_none=True)

    @field_validator("resolution_note", mode="before")
    @classmethod
    def _clean_note(cls, value: str | None) -> str | None:
        return _clean_optional_text(value)


class RefundRequestDecisionRequest(BaseModel):
    """Rejection or cancellation reason payload for a refund request."""

    model_config = ConfigDict(extra="forbid")

    resolution_note: str | None = Field(default=None, max_length=300)

    @field_validator("resolution_note", mode="before")
    @classmethod
    def _clean_note(cls, value: str | None) -> str | None:
        return _clean_optional_text(value)


class RefundRequestItemResponse(BaseModel):
    """Itemized refund request line representation."""

    id: UUID
    order_item_id: UUID
    product_id: UUID
    requested_qty: Decimal
    requested_amount: Decimal
    approved_amount: Decimal | None
    reason: str | None


class LinkedStripeRefundSummary(BaseModel):
    """Summary of the authoritative Stripe refund record linked to a refund request."""

    id: UUID
    stripe_refund_id: str | None
    amount: Decimal
    reason: str
    status: RefundStatus
    created_at: datetime


class LinkedReturnSummary(BaseModel):
    """Summary of a physical return associated with a refund request."""

    id: UUID
    return_number: str
    status: ReturnStatus
    return_method: ReturnMethod
    created_at: datetime


class RefundRequestResponse(BaseModel):
    """Full refund request detail DTO."""

    id: UUID
    request_number: str
    order_id: UUID
    order_number: str | None = None
    customer_id: UUID
    requested_by_user_id: UUID
    status: RefundRequestStatus
    reason_code: RefundReasonCode
    reason: str
    requires_return: bool
    requested_amount: Decimal
    approved_amount: Decimal | None
    refund_id: UUID | None
    approval_idempotency_key: str | None
    refund: LinkedStripeRefundSummary | None = None
    linked_returns: list[LinkedReturnSummary] = Field(default_factory=list)
    reviewed_by_user_id: UUID | None
    reviewed_at: datetime | None
    approved_by_user_id: UUID | None
    approved_at: datetime | None
    rejected_by_user_id: UUID | None
    rejected_at: datetime | None
    cancelled_by_user_id: UUID | None
    cancelled_at: datetime | None
    resolution_note: str | None
    version: int
    created_at: datetime
    updated_at: datetime
    items: list[RefundRequestItemResponse] = Field(default_factory=list)


class RefundRequestListResponse(BaseModel):
    """Paginated refund requests listing."""

    items: list[RefundRequestResponse]
    total: int
    limit: int
    offset: int


class AdminRefundLedgerItemResponse(BaseModel):
    """Stripe refund ledger row joined with order and payment metadata for admin monitoring."""

    id: UUID
    order_id: UUID
    order_number: str
    payment_id: UUID
    payment_status: PaymentStatus
    stripe_refund_id: str | None
    amount: Decimal
    reason: str
    status: RefundStatus
    initiated_by_user_id: UUID | None
    created_at: datetime


class AdminRefundLedgerListResponse(BaseModel):
    """Paginated listing of Stripe refund ledger entries."""

    items: list[AdminRefundLedgerItemResponse]
    total: int
    limit: int
    offset: int


class ReturnItemCreateInput(BaseModel):
    """Item and requested quantity when opening a physical return."""

    model_config = ConfigDict(extra="forbid")

    order_item_id: UUID
    requested_qty: Decimal

    @field_validator("requested_qty", mode="before")
    @classmethod
    def _validate_qty(cls, value: object) -> Decimal:
        return _parse_strict_qty(value, field_name="requested_qty", allow_zero=False)


class ReturnCreateRequest(BaseModel):
    """Customer request to initiate a physical product return."""

    model_config = ConfigDict(extra="forbid")

    return_method: ReturnMethod = ReturnMethod.IN_STORE_DROP_OFF
    reason: str = Field(min_length=3, max_length=300)
    refund_request_id: UUID | None = None
    notes: str | None = Field(default=None, max_length=500)
    items: list[ReturnItemCreateInput] = Field(min_length=1, max_length=100)

    @field_validator("reason")
    @classmethod
    def _validate_reason(cls, value: str) -> str:
        return _clean_required_text(value, field_name="reason")

    @field_validator("notes", mode="before")
    @classmethod
    def _clean_notes(cls, value: str | None) -> str | None:
        return _clean_optional_text(value)

    @model_validator(mode="after")
    def _no_duplicate_items(self) -> "ReturnCreateRequest":
        seen: set[UUID] = set()
        for item in self.items:
            if item.order_item_id in seen:
                raise ValueError("Duplicate order_item_id in return items.")
            seen.add(item.order_item_id)
        return self


class AdminReturnCreateRequest(ReturnCreateRequest):
    """Manager-initiated physical return payload (can record immediate desk receipt)."""

    receive_immediately: bool = False


class ReturnDecisionRequest(BaseModel):
    """Optional note/reason for authorizing, rejecting, or cancelling a return."""

    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(default=None, max_length=500)

    @field_validator("note", mode="before")
    @classmethod
    def _clean_note(cls, value: str | None) -> str | None:
        return _clean_optional_text(value)


class ReturnReceiveItemInput(BaseModel):
    """Physically received quantity for one return line item."""

    model_config = ConfigDict(extra="forbid")

    return_item_id: UUID
    received_qty: Decimal

    @field_validator("received_qty", mode="before")
    @classmethod
    def _validate_qty(cls, value: object) -> Decimal:
        return _parse_strict_qty(value, field_name="received_qty", allow_zero=False)


class ReturnReceiveRequest(BaseModel):
    """Manager receipt confirmation payload for physical returned items."""

    model_config = ConfigDict(extra="forbid")

    items: list[ReturnReceiveItemInput] = Field(min_length=1, max_length=100)
    notes: str | None = Field(default=None, max_length=500)

    @field_validator("notes", mode="before")
    @classmethod
    def _clean_notes(cls, value: str | None) -> str | None:
        return _clean_optional_text(value)

    @model_validator(mode="after")
    def _no_duplicate_items(self) -> "ReturnReceiveRequest":
        seen: set[UUID] = set()
        for item in self.items:
            if item.return_item_id in seen:
                raise ValueError("Duplicate return_item_id in receive payload.")
            seen.add(item.return_item_id)
        return self


class ReturnInspectItemInput(BaseModel):
    """Inspection disposition breakdown for a received return line item."""

    model_config = ConfigDict(extra="forbid")

    return_item_id: UUID
    restockable_qty: Decimal = Field(default=_ZERO_QTY)
    damaged_qty: Decimal = Field(default=_ZERO_QTY)
    disposed_qty: Decimal = Field(default=_ZERO_QTY)
    inspection_note: str | None = Field(default=None, max_length=300)

    @field_validator("restockable_qty", "damaged_qty", "disposed_qty", mode="before")
    @classmethod
    def _validate_qty(cls, value: object) -> Decimal:
        return _parse_strict_qty(value, field_name="inspection_qty", allow_zero=True)

    @field_validator("inspection_note", mode="before")
    @classmethod
    def _clean_note(cls, value: str | None) -> str | None:
        return _clean_optional_text(value)


class ReturnInspectRequest(BaseModel):
    """Manager inspection payload triggering RETURN_RESTOCK for restockable quantities only."""

    model_config = ConfigDict(extra="forbid")

    items: list[ReturnInspectItemInput] = Field(min_length=1, max_length=100)
    inspection_notes: str | None = Field(default=None, max_length=500)

    @field_validator("inspection_notes", mode="before")
    @classmethod
    def _clean_notes(cls, value: str | None) -> str | None:
        return _clean_optional_text(value)

    @model_validator(mode="after")
    def _no_duplicate_items(self) -> "ReturnInspectRequest":
        seen: set[UUID] = set()
        for item in self.items:
            if item.return_item_id in seen:
                raise ValueError("Duplicate return_item_id in inspect payload.")
            seen.add(item.return_item_id)
        return self


class ReturnItemResponse(BaseModel):
    """Detailed physical return line item DTO."""

    id: UUID
    order_item_id: UUID
    product_id: UUID
    sku_snapshot: str
    product_name_snapshot: str
    pricing_unit_snapshot: PricingUnit
    requested_qty: Decimal
    received_qty: Decimal
    restockable_qty: Decimal
    damaged_qty: Decimal
    disposed_qty: Decimal
    inspection_note: str | None


class ReturnResponse(BaseModel):
    """Full physical return authorization, receipt, and inspection DTO."""

    id: UUID
    return_number: str
    order_id: UUID
    order_number: str | None = None
    customer_id: UUID
    refund_request_id: UUID | None
    requested_by_user_id: UUID
    return_method: ReturnMethod
    status: ReturnStatus
    reason: str
    authorized_by_user_id: UUID | None
    authorized_at: datetime | None
    received_by_user_id: UUID | None
    received_at: datetime | None
    inspected_by_user_id: UUID | None
    inspected_at: datetime | None
    rejected_by_user_id: UUID | None
    rejected_at: datetime | None
    cancelled_by_user_id: UUID | None
    cancelled_at: datetime | None
    notes: str | None
    inspection_notes: str | None
    version: int
    created_at: datetime
    updated_at: datetime
    items: list[ReturnItemResponse]


class ReturnListResponse(BaseModel):
    """Paginated physical returns listing."""

    items: list[ReturnResponse]
    total: int
    limit: int
    offset: int
