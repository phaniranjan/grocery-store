from datetime import UTC, date, datetime, time
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.money import ZERO_EUR, quantize_eur, to_decimal
from app.modules.slots.models import FulfilmentType


def _normalize_utc_datetime(value: datetime, *, field_name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must include a timezone offset.")
    return value.astimezone(UTC)


def parse_non_negative_eur_query(value: object, *, field_name: str) -> Decimal:
    if isinstance(value, float):
        raise ValueError(f"Binary float values are forbidden for {field_name}.")
    if not isinstance(value, (Decimal, int, str)) or isinstance(value, bool):
        raise ValueError(f"{field_name} must be a decimal string, Decimal, or integer.")
    amount = to_decimal(value)
    if amount < ZERO_EUR:
        raise ValueError(f"{field_name} cannot be negative.")
    quantized = quantize_eur(amount)
    if quantized != amount:
        raise ValueError(f"{field_name} cannot exceed 2 decimal places.")
    return quantized


class SlotResponse(BaseModel):
    """Serialized delivery or Click & Collect slot with live remaining capacity."""

    id: UUID
    slot_type: FulfilmentType
    slot_date: date
    starts_at: datetime
    ends_at: datetime
    cutoff_at: datetime
    max_orders: int
    reserved_count: int
    remaining_capacity: int
    is_blocked: bool
    is_open: bool


class FulfilmentQuoteResponse(BaseModel):
    """Eircode geographic serviceability check and delivery/collection fee quote.

    `serviceable` reflects only geographic/fulfilment-mode coverage; checkout still enforces
    `meets_min_order` separately (`merchandise_subtotal_incl_vat >= store_settings.min_order_eur`).
    """

    slot_type: FulfilmentType
    serviceable: bool = Field(
        description=(
            "Geographic serviceability for the selected fulfilment mode (COLLECTION is always "
            "serviceable). Independent of minimum-order eligibility (`meets_min_order`)."
        )
    )
    reason_code: str | None = None
    message: str | None = None
    normalized_eircode: str | None = None
    matched_prefix: str | None = None
    merchandise_subtotal_incl_vat: Decimal
    fee_incl_vat: Decimal
    min_order_eur: Decimal
    meets_min_order: bool = Field(
        description=(
            "Whether `merchandise_subtotal_incl_vat` meets `min_order_eur`. Required separately "
            "at checkout even when `serviceable` is true."
        )
    )
    free_delivery_threshold_eur: Decimal | None = None
    free_delivery_applied: bool = False


class PublicSlotListResponse(BaseModel):
    """Storefront list of open fulfilment slots with optional Eircode fee quote."""

    items: list[SlotResponse]
    total: int
    quote: FulfilmentQuoteResponse | None = None


class AdminSlotListResponse(BaseModel):
    """Operational admin list of all matching fulfilment slots."""

    items: list[SlotResponse]
    total: int


class SlotCreateRequest(BaseModel):
    """Admin request payload to create an ad-hoc delivery or collection slot."""

    slot_type: FulfilmentType
    slot_date: date | None = None
    starts_at: datetime
    ends_at: datetime
    cutoff_at: datetime
    max_orders: int = Field(gt=0)
    is_blocked: bool = False

    @field_validator("starts_at", mode="after")
    @classmethod
    def _validate_starts_at(cls, value: datetime) -> datetime:
        return _normalize_utc_datetime(value, field_name="starts_at")

    @field_validator("ends_at", mode="after")
    @classmethod
    def _validate_ends_at(cls, value: datetime) -> datetime:
        return _normalize_utc_datetime(value, field_name="ends_at")

    @field_validator("cutoff_at", mode="after")
    @classmethod
    def _validate_cutoff_at(cls, value: datetime) -> datetime:
        return _normalize_utc_datetime(value, field_name="cutoff_at")

    @model_validator(mode="after")
    def _validate_window(self) -> "SlotCreateRequest":
        if self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be strictly later than starts_at.")
        if self.cutoff_at > self.starts_at:
            raise ValueError("cutoff_at must be less than or equal to starts_at.")
        return self


class SlotTemplateInput(BaseModel):
    """Recurring local Europe/Dublin time-window template used to generate slots."""

    slot_type: FulfilmentType
    days_of_week: list[int] | None = Field(
        default=None,
        description="Optional ISO Python weekdays (0=Monday .. 6=Sunday); defaults to all days.",
    )
    start_time: time
    end_time: time
    cutoff_minutes_before: int = Field(default=120, ge=0, le=10080)
    max_orders: int = Field(gt=0)
    is_blocked: bool = False

    @field_validator("days_of_week")
    @classmethod
    def _validate_days_of_week(cls, value: list[int] | None) -> list[int] | None:
        if value is None:
            return None
        if not value:
            raise ValueError("days_of_week cannot be an empty list (omit or pass null for all).")
        deduped: list[int] = []
        for day in value:
            if day < 0 or day > 6:
                raise ValueError("days_of_week entries must be integers from 0 (Mon) to 6 (Sun).")
            if day not in deduped:
                deduped.append(day)
        return deduped

    @model_validator(mode="after")
    def _validate_times(self) -> "SlotTemplateInput":
        if self.end_time <= self.start_time:
            raise ValueError("end_time must be strictly later than start_time.")
        return self


class SlotGenerateRequest(BaseModel):
    """Admin request payload to generate slots over a range of days from templates."""

    start_date: date | None = None
    days: int = Field(default=7, ge=1, le=60)
    skip_existing: bool = True
    templates: list[SlotTemplateInput] = Field(min_length=1, max_length=50)


class SlotGenerateResponse(BaseModel):
    """Result summary for batch slot generation."""

    created_count: int
    skipped_count: int
    items: list[SlotResponse]


class SlotUpdateRequest(BaseModel):
    """Admin request payload to adjust slot capacity, cutoff, or block status."""

    max_orders: int | None = Field(default=None, gt=0)
    is_blocked: bool | None = None
    cutoff_at: datetime | None = None

    @field_validator("cutoff_at", mode="after")
    @classmethod
    def _validate_cutoff_at(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        return _normalize_utc_datetime(value, field_name="cutoff_at")

    @model_validator(mode="after")
    def _require_non_empty_and_non_null(self) -> "SlotUpdateRequest":
        if not self.model_fields_set:
            raise ValueError("At least one field (max_orders, is_blocked, cutoff_at) must be set.")
        for field_name in ("max_orders", "is_blocked", "cutoff_at"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null.")
        return self
