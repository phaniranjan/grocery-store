from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.core.money import to_decimal
from app.modules.catalogue.models import PricingUnit
from app.modules.customers.models import SubstitutionPreference
from app.modules.orders.models import (
    CollectionFulfilmentStatus,
    DeliveryAttemptOutcome,
    DeliveryFulfilmentStatus,
    OrderStatus,
    PickStatus,
)
from app.modules.payments.models import PaymentStatus, RefundStatus
from app.modules.slots.models import FulfilmentType

_QTY_SCALE = Decimal("0.001")
_ZERO_QTY = Decimal("0.000")
_MAX_QTY = Decimal("9999999.999")


def _strip_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


class OrderItemPickAction(StrEnum):
    """Picker actions supported when resolving a PENDING order line item."""

    PICKED = "PICKED"
    OUT_OF_STOCK = "OUT_OF_STOCK"


class OrderSubstitutionResponse(BaseModel):
    """Recorded item substitution details including store-absorbed or refunded price delta."""

    id: UUID
    order_item_id: UUID
    original_product_id: UUID
    substitute_product_id: UUID
    substitute_name_snapshot: str
    original_unit_price: Decimal
    substitute_unit_price: Decimal
    refund_delta_eur: Decimal
    picker_user_id: UUID
    created_at: datetime


class OrderItemResponse(BaseModel):
    """Order line item with immutable checkout snapshot and picking/substitution state."""

    id: UUID
    product_id: UUID
    product_name_snapshot: str
    sku_snapshot: str
    tax_category_code_snapshot: str
    pricing_unit: PricingUnit
    ordered_qty: Decimal
    picked_qty: Decimal | None
    actual_weight_grams: int | None
    unit_price_incl_vat: Decimal
    discount_allocated: Decimal
    vat_rate: Decimal
    vat_amount: Decimal
    deposit_amount: Decimal
    line_total: Decimal
    substitution_pref: SubstitutionPreference
    pick_status: PickStatus
    substitution: OrderSubstitutionResponse | None = None


class OrderSlotSummaryResponse(BaseModel):
    """Booked delivery or collection time window summary attached to an order."""

    id: UUID
    slot_type: FulfilmentType
    slot_date: date
    starts_at: datetime
    ends_at: datetime
    cutoff_at: datetime


class DeliveryAttemptResponse(BaseModel):
    """Single dispatch and completion attempt record for a home delivery order."""

    id: UUID
    order_id: UUID
    attempt_number: int
    driver_name: str
    outcome: DeliveryAttemptOutcome
    failure_reason: str | None
    dispatched_by_user_id: UUID
    completed_by_user_id: UUID | None
    dispatched_at: datetime
    completed_at: datetime | None


class DeliveryFulfilmentSnapshotResponse(BaseModel):
    """Immutable delivery destination and fulfilment state for an order."""

    recipient_name: str
    phone: str
    line_1: str
    line_2: str | None
    city: str
    county: str
    eircode: str
    delivery_notes: str | None
    driver_name: str | None
    status: DeliveryFulfilmentStatus
    pii_masked_at: datetime | None
    dispatched_at: datetime | None
    delivered_at: datetime | None
    attempts: list[DeliveryAttemptResponse] = Field(default_factory=list)


class CollectionFulfilmentSnapshotResponse(BaseModel):
    """Click & Collect staging code and fulfilment state for an order."""

    pickup_code: str
    staging_zone: str | None = None
    status: CollectionFulfilmentStatus
    ready_at: datetime | None
    collected_at: datetime | None
    verified_by_user_id: UUID | None


class OrderStatusHistoryResponse(BaseModel):
    """Append-only state transition record for an order."""

    id: UUID
    from_status: OrderStatus | None
    to_status: OrderStatus
    changed_by_user_id: UUID | None
    reason: str | None
    created_at: datetime


class OrderRefundResponse(BaseModel):
    """Refund record associated with an order payment."""

    id: UUID
    stripe_refund_id: str | None
    amount: Decimal
    reason: str
    status: RefundStatus
    initiated_by_user_id: UUID | None
    created_at: datetime


class OrderPaymentSummaryResponse(BaseModel):
    """Payment authorization, capture, and cumulative refund state for an order."""

    id: UUID
    stripe_payment_intent_id: str
    status: PaymentStatus
    amount_authorized: Decimal
    amount_captured: Decimal
    amount_refunded: Decimal
    currency: str
    refunds: list[OrderRefundResponse]


class OrderPaymentSessionResponse(BaseModel):
    """Retryable Stripe PaymentIntent session secret for a PENDING_PAYMENT order."""

    order_id: UUID
    order_number: str
    payment_intent_id: str
    client_secret: str
    stripe_status: str
    currency: str
    amount_eur: Decimal


class OrderSummaryResponse(BaseModel):
    """Compact order representation used in customer and admin list endpoints."""

    id: UUID
    order_number: str
    customer_id: UUID
    slot_id: UUID
    fulfilment_type: FulfilmentType
    status: OrderStatus
    subtotal_incl_vat: Decimal
    discount_amount: Decimal
    loyalty_points_redeemed: int = 0
    loyalty_discount_amount: Decimal = Decimal("0.00")
    delivery_fee_incl_vat: Decimal
    delivery_fee_vat: Decimal
    deposit_total: Decimal
    vat_total: Decimal
    total_amount: Decimal
    item_count: int
    version: int
    slot: OrderSlotSummaryResponse | None
    created_at: datetime
    updated_at: datetime


class OrderDetailResponse(OrderSummaryResponse):
    """Full order aggregate detail including line items, fulfilment, history, and payment."""

    promotion_id: UUID | None
    customer_notes: str | None
    items: list[OrderItemResponse]
    delivery_fulfilment: DeliveryFulfilmentSnapshotResponse | None = None
    collection_fulfilment: CollectionFulfilmentSnapshotResponse | None = None
    status_history: list[OrderStatusHistoryResponse]
    payment: OrderPaymentSummaryResponse | None = None


class OrderListResponse(BaseModel):
    """Paginated listing of order summaries."""

    items: list[OrderSummaryResponse]
    total: int
    limit: int
    offset: int


class CustomerOrderCancelRequest(BaseModel):
    """Optional cancellation reason submitted when a customer cancels an order before cutoff."""

    reason: str | None = Field(default=None, max_length=300)

    @field_validator("reason", mode="before")
    @classmethod
    def _clean_reason(cls, value: str | None) -> str | None:
        return _strip_optional_text(value)


class AdminOrderStatusTransitionRequest(BaseModel):
    """Admin/picker request to transition an order status up to PACKED or CANCELLED."""

    to_status: OrderStatus
    reason: str | None = Field(default=None, max_length=300)

    @field_validator("reason", mode="before")
    @classmethod
    def _clean_reason(cls, value: str | None) -> str | None:
        return _strip_optional_text(value)


def _validate_optional_decimal_qty(value: object, *, field_name: str) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, float):
        raise ValueError(f"Binary float values are forbidden for {field_name}.")
    if not isinstance(value, (Decimal, int, str)) or isinstance(value, bool):
        raise ValueError(f"{field_name} must be a Decimal, integer, or decimal string.")
    dec = to_decimal(value)
    if dec < _ZERO_QTY or dec > _MAX_QTY or dec != dec.quantize(_QTY_SCALE):
        raise ValueError(
            f"{field_name} must be non-negative and fit Numeric(10, 3) with at most 3 decimals."
        )
    return dec.quantize(_QTY_SCALE)


class OrderItemPickRequest(BaseModel):
    """Picker item resolution request marking a line PICKED or OUT_OF_STOCK."""

    action: OrderItemPickAction
    picked_qty: Decimal | None = None
    actual_weight_grams: int | None = Field(default=None, ge=0, le=100_000)

    @field_validator("picked_qty", mode="before")
    @classmethod
    def _validate_picked_qty(cls, value: object) -> Decimal | None:
        return _validate_optional_decimal_qty(value, field_name="picked_qty")


class OrderItemSubstituteRequest(BaseModel):
    """Picker request substituting an unavailable ALLOW_SIMILAR line with another product."""

    substitute_product_id: UUID
    substitute_qty: Decimal | None = None
    reason: str | None = Field(default=None, max_length=300)

    @field_validator("substitute_qty", mode="before")
    @classmethod
    def _validate_substitute_qty(cls, value: object) -> Decimal | None:
        return _validate_optional_decimal_qty(value, field_name="substitute_qty")

    @field_validator("reason", mode="before")
    @classmethod
    def _clean_reason(cls, value: str | None) -> str | None:
        return _strip_optional_text(value)


class LocalPaymentSimulationRequest(BaseModel):
    """Explicit local-only payment simulation request payload (APP_ENV='local' only)."""

    outcome: Literal["succeeded", "canceled"] = "succeeded"
