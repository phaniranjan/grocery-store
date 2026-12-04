from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.modules.orders.models import DeliveryFulfilmentStatus, OrderStatus
from app.modules.orders.schemas import OrderSlotSummaryResponse


def _clean_required_text(value: str, *, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} cannot be blank.")
    return cleaned


def _clean_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


class DeliveryCompletionOutcome(StrEnum):
    """Supported driver completion outcomes for an OUT_FOR_DELIVERY order."""

    DELIVERED = "DELIVERED"
    FAILED = "FAILED"


class DeliveryManifestItemResponse(BaseModel):
    """Dispatcher route manifest entry combining order summary, slot, and address snapshot."""

    order_id: UUID
    order_number: str
    order_status: OrderStatus
    slot_id: UUID
    slot: OrderSlotSummaryResponse | None
    item_count: int
    total_amount: Decimal
    customer_notes: str | None
    delivery_status: DeliveryFulfilmentStatus
    recipient_name: str
    phone: str
    line_1: str
    line_2: str | None
    city: str
    county: str
    eircode: str
    delivery_notes: str | None
    driver_name: str | None
    dispatched_at: datetime | None
    delivered_at: datetime | None
    attempt_count: int = 0
    order_created_at: datetime


class DeliveryManifestListResponse(BaseModel):
    """Paginated delivery route manifest response."""

    items: list[DeliveryManifestItemResponse]
    total: int
    limit: int
    offset: int


class DeliveryDispatchRequest(BaseModel):
    """Request payload to assign a driver and dispatch a PACKED delivery order."""

    driver_name: str = Field(min_length=1, max_length=120)
    note: str | None = Field(default=None, max_length=300)

    @field_validator("driver_name", mode="before")
    @classmethod
    def _validate_driver_name(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("driver_name must be a string.")
        return _clean_required_text(value, field_name="driver_name")

    @field_validator("note", mode="before")
    @classmethod
    def _validate_note(cls, value: object) -> str | None:
        if value is not None and not isinstance(value, str):
            raise ValueError("note must be a string.")
        return _clean_optional_text(value)


class DeliveryCompleteRequest(BaseModel):
    """Request payload recording drop-off completion or a failed delivery attempt."""

    outcome: DeliveryCompletionOutcome
    reason: str | None = Field(default=None, max_length=300)

    @field_validator("reason", mode="before")
    @classmethod
    def _validate_reason(cls, value: object) -> str | None:
        if value is not None and not isinstance(value, str):
            raise ValueError("reason must be a string.")
        return _clean_optional_text(value)
