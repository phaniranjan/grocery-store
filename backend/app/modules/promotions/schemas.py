import re
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.money import quantize_eur, to_decimal
from app.modules.promotions.calculator import ZERO_EUR, normalize_promo_code
from app.modules.promotions.models import DiscountType, PromotionLifecycleStatus

_PROMO_CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{1,39}$")


def _parse_money(value: object, *, field_name: str, allow_zero: bool) -> Decimal:
    if isinstance(value, float):
        raise ValueError(f"Binary float values are forbidden for {field_name}.")
    if not isinstance(value, (Decimal, int, str)) or isinstance(value, bool):
        raise ValueError(f"{field_name} must be a decimal string, Decimal, or integer.")
    amount = to_decimal(value)
    if allow_zero:
        if amount < ZERO_EUR:
            raise ValueError(f"{field_name} cannot be negative.")
    elif amount <= ZERO_EUR:
        raise ValueError(f"{field_name} must be greater than zero.")
    quantized = quantize_eur(amount)
    if quantized != amount:
        raise ValueError(f"{field_name} cannot exceed 2 decimal places.")
    return quantized


def _normalize_utc_datetime(value: datetime, *, field_name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must include a timezone offset.")
    return value.astimezone(UTC)


def _normalize_validated_code(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Promotion code must be a string.")
    normalized = normalize_promo_code(value)
    if not _PROMO_CODE_RE.match(normalized):
        raise ValueError("Promotion code must be 2-40 characters of letters, digits, '-' or '_'.")
    return normalized


class PromotionCreateRequest(BaseModel):
    """Admin request payload to create a promotional discount code."""

    code: str
    discount_type: DiscountType
    discount_value: Decimal
    min_order_eur: Decimal = ZERO_EUR
    max_discount_eur: Decimal | None = None
    max_total_uses: int | None = Field(default=None, gt=0)
    max_uses_per_customer: int = Field(default=1, gt=0)
    starts_at: datetime
    ends_at: datetime
    is_active: bool = True

    @field_validator("code", mode="before")
    @classmethod
    def _validate_code(cls, value: object) -> str:
        return _normalize_validated_code(value)

    @field_validator("discount_value", mode="before")
    @classmethod
    def _validate_discount_value(cls, value: object) -> Decimal:
        return _parse_money(value, field_name="discount_value", allow_zero=False)

    @field_validator("min_order_eur", mode="before")
    @classmethod
    def _validate_min_order_eur(cls, value: object) -> Decimal:
        return _parse_money(value, field_name="min_order_eur", allow_zero=True)

    @field_validator("max_discount_eur", mode="before")
    @classmethod
    def _validate_max_discount_eur(cls, value: object) -> Decimal | None:
        if value is None:
            return None
        return _parse_money(value, field_name="max_discount_eur", allow_zero=False)

    @field_validator("starts_at", mode="after")
    @classmethod
    def _validate_starts_at(cls, value: datetime) -> datetime:
        return _normalize_utc_datetime(value, field_name="starts_at")

    @field_validator("ends_at", mode="after")
    @classmethod
    def _validate_ends_at(cls, value: datetime) -> datetime:
        return _normalize_utc_datetime(value, field_name="ends_at")

    @model_validator(mode="after")
    def _validate_business_bounds(self) -> "PromotionCreateRequest":
        if self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be strictly later than starts_at.")
        if self.discount_type == DiscountType.PERCENTAGE and self.discount_value > Decimal(
            "100.00"
        ):
            raise ValueError("Percentage discount_value cannot exceed 100.00.")
        return self


class PromotionUpdateRequest(BaseModel):
    """Admin request payload to partially update a promotion."""

    discount_type: DiscountType | None = None
    discount_value: Decimal | None = None
    min_order_eur: Decimal | None = None
    max_discount_eur: Decimal | None = None
    max_total_uses: int | None = Field(default=None, gt=0)
    max_uses_per_customer: int | None = Field(default=None, gt=0)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    is_active: bool | None = None

    @field_validator("discount_value", mode="before")
    @classmethod
    def _validate_discount_value(cls, value: object) -> Decimal | None:
        if value is None:
            return None
        return _parse_money(value, field_name="discount_value", allow_zero=False)

    @field_validator("min_order_eur", mode="before")
    @classmethod
    def _validate_min_order_eur(cls, value: object) -> Decimal | None:
        if value is None:
            return None
        return _parse_money(value, field_name="min_order_eur", allow_zero=True)

    @field_validator("max_discount_eur", mode="before")
    @classmethod
    def _validate_max_discount_eur(cls, value: object) -> Decimal | None:
        if value is None:
            return None
        return _parse_money(value, field_name="max_discount_eur", allow_zero=False)

    @field_validator("starts_at", mode="after")
    @classmethod
    def _validate_starts_at(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        return _normalize_utc_datetime(value, field_name="starts_at")

    @field_validator("ends_at", mode="after")
    @classmethod
    def _validate_ends_at(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        return _normalize_utc_datetime(value, field_name="ends_at")

    @model_validator(mode="after")
    def _validate_patch_semantics(self) -> "PromotionUpdateRequest":
        if not self.model_fields_set:
            raise ValueError("At least one updatable promotion field must be provided.")
        non_nullable = (
            "discount_type",
            "discount_value",
            "min_order_eur",
            "max_uses_per_customer",
            "starts_at",
            "ends_at",
            "is_active",
        )
        for field_name in non_nullable:
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null.")
        if (
            self.starts_at is not None
            and self.ends_at is not None
            and self.ends_at <= self.starts_at
        ):
            raise ValueError("ends_at must be strictly later than starts_at.")
        if (
            self.discount_type == DiscountType.PERCENTAGE
            and self.discount_value is not None
            and self.discount_value > Decimal("100.00")
        ):
            raise ValueError("Percentage discount_value cannot exceed 100.00.")
        return self


class PromotionResponse(BaseModel):
    """Promotion configuration representation returned to store admins."""

    id: UUID
    code: str
    discount_type: DiscountType
    discount_value: Decimal
    min_order_eur: Decimal
    max_discount_eur: Decimal | None
    max_total_uses: int | None
    max_uses_per_customer: int
    current_uses: int
    starts_at: datetime
    ends_at: datetime
    is_active: bool
    lifecycle_status: PromotionLifecycleStatus


class AdminPromotionListResponse(BaseModel):
    """List envelope for admin promotion management."""

    items: list[PromotionResponse]
    total: int
    limit: int = 50
    offset: int = 0


class AdminPromotionDetailResponse(BaseModel):
    """Single promotion summary including aggregate redemption metrics."""

    promotion: PromotionResponse
    redemption_count: int
    total_discount_granted_eur: Decimal


class AdminPromotionRedemptionItemResponse(BaseModel):
    """One recorded promotion redemption linked to an order and customer."""

    id: UUID
    promotion_id: UUID
    order_id: UUID
    order_number: str
    order_status: str
    customer_id: UUID
    customer_email: str
    discount_applied_eur: Decimal
    created_at: datetime


class AdminPromotionRedemptionListResponse(BaseModel):
    """Paginated redemption ledger for a single promotion."""

    items: list[AdminPromotionRedemptionItemResponse]
    total: int
    limit: int
    offset: int
    total_discount_granted_eur: Decimal


class ActivePromotionSummaryResponse(BaseModel):
    """Customer-safe active promotion offer summary."""

    id: UUID
    code: str
    discount_type: DiscountType
    discount_value: Decimal
    min_order_eur: Decimal
    max_discount_eur: Decimal | None
    ends_at: datetime
    max_uses_per_customer: int
    customer_redemptions_used: int | None = None
    remaining_uses_for_customer: int | None = None
    eligible_for_customer: bool = True


class ActivePromotionsListResponse(BaseModel):
    """List of currently live promotions discoverable by customers."""

    items: list[ActivePromotionSummaryResponse]
    total: int


class CartPromoApplyRequest(BaseModel):
    """Customer request to apply a promotional code to their shopping cart."""

    code: str

    @field_validator("code", mode="before")
    @classmethod
    def _validate_code(cls, value: object) -> str:
        return _normalize_validated_code(value)


class PromoValidateRequest(BaseModel):
    """Request to validate a promotional code against the customer's authoritative cart."""

    code: str

    @field_validator("code", mode="before")
    @classmethod
    def _validate_code(cls, value: object) -> str:
        return _normalize_validated_code(value)


class PromoValidationResponse(BaseModel):
    """Advisory validation preview computed from server-side cart merchandise lines."""

    valid: bool
    code: str
    reason_code: str | None = None
    message: str | None = None
    redemption_advisory: bool = Field(
        default=True,
        description=(
            "Promotion validation and cart attachment are advisory and do not reserve or "
            "consume a redemption; checkout must lock the promotion row FOR UPDATE, "
            "revalidate global/per-customer limits, and record the redemption atomically."
        ),
    )
    discount_type: DiscountType | None = None
    discount_value: Decimal | None = None
    merchandise_subtotal_incl_vat: Decimal
    discount_amount: Decimal
    line_allocations: list[Decimal]
    discounted_subtotal_incl_vat: Decimal
