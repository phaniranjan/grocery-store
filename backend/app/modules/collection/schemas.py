from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.modules.orders.models import CollectionFulfilmentStatus, OrderStatus
from app.modules.orders.schemas import OrderSlotSummaryResponse


def _clean_required_text(value: object, *, field_name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string.")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} cannot be blank.")
    return cleaned


def _clean_optional_text(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Value must be a string.")
    stripped = value.strip()
    return stripped or None


class CollectionQueueItemResponse(BaseModel):
    """Click & Collect order entry listed on the store collection desk queue."""

    order_id: UUID
    order_number: str
    order_status: OrderStatus
    slot_id: UUID
    slot: OrderSlotSummaryResponse | None
    item_count: int
    total_amount: Decimal
    customer_name: str | None
    customer_phone: str | None
    customer_notes: str | None
    pickup_code: str
    staging_zone: str | None
    collection_status: CollectionFulfilmentStatus
    ready_at: datetime | None
    collected_at: datetime | None
    verified_by_user_id: UUID | None
    order_created_at: datetime


class CollectionQueueListResponse(BaseModel):
    """Paginated Click & Collect staging and handover queue response."""

    items: list[CollectionQueueItemResponse]
    total: int
    limit: int
    offset: int


class CollectionReadyRequest(BaseModel):
    """Request payload assigning a staging zone and marking a PACKED order READY."""

    staging_zone: str = Field(min_length=1, max_length=64)
    note: str | None = Field(default=None, max_length=300)

    @field_validator("staging_zone", mode="before")
    @classmethod
    def _validate_staging_zone(cls, value: object) -> str:
        return _clean_required_text(value, field_name="staging_zone")

    @field_validator("note", mode="before")
    @classmethod
    def _validate_note(cls, value: object) -> str | None:
        return _clean_optional_text(value)


class CollectionHandoverRequest(BaseModel):
    """Request payload verifying the customer pickup_code at collection handover."""

    pickup_code: str = Field(min_length=1, max_length=12)
    note: str | None = Field(default=None, max_length=300)

    @field_validator("pickup_code", mode="before")
    @classmethod
    def _validate_pickup_code(cls, value: object) -> str:
        return _clean_required_text(value, field_name="pickup_code").upper()

    @field_validator("note", mode="before")
    @classmethod
    def _validate_note(cls, value: object) -> str | None:
        return _clean_optional_text(value)
