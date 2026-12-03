from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.money import to_decimal
from app.modules.catalogue.models import PricingUnit
from app.modules.catalogue.schemas import TaxCategorySummaryResponse
from app.modules.customers.models import SubstitutionPreference

_MAX_QUANTITY = Decimal("9999999.999")
_QTY_SCALE = Decimal("0.001")


def _parse_positive_qty(value: object) -> Decimal:
    if isinstance(value, float):
        raise ValueError("Binary float values are forbidden for cart quantities.")
    if not isinstance(value, (Decimal, int, str)) or isinstance(value, bool):
        raise ValueError("Quantity must be a decimal string, Decimal, or integer.")
    qty = to_decimal(value)
    if qty <= Decimal("0"):
        raise ValueError("Quantity must be greater than zero.")
    if qty > _MAX_QUANTITY or qty != qty.quantize(_QTY_SCALE):
        raise ValueError("Quantity cannot exceed Numeric(10, 3) precision or 3 decimal places.")
    return qty.quantize(_QTY_SCALE)


class CartItemAddRequest(BaseModel):
    """Payload to add or increment a product in the customer's shopping cart."""

    product_id: UUID
    quantity: Decimal
    substitution_pref: SubstitutionPreference | None = None

    @field_validator("quantity", mode="before")
    @classmethod
    def _validate_quantity(cls, value: object) -> Decimal:
        return _parse_positive_qty(value)


class CartItemUpdateRequest(BaseModel):
    """Payload to set explicit quantity and/or substitution preference for a cart item."""

    quantity: Decimal | None = None
    substitution_pref: SubstitutionPreference | None = None

    @field_validator("quantity", mode="before")
    @classmethod
    def _validate_quantity(cls, value: object) -> Decimal | None:
        if value is None:
            return None
        return _parse_positive_qty(value)

    @model_validator(mode="after")
    def _require_non_empty_and_non_null(self) -> "CartItemUpdateRequest":
        if not self.model_fields_set:
            raise ValueError("At least one field (quantity or substitution_pref) must be provided.")
        if "quantity" in self.model_fields_set and self.quantity is None:
            raise ValueError("quantity cannot be null.")
        if "substitution_pref" in self.model_fields_set and self.substitution_pref is None:
            raise ValueError("substitution_pref cannot be null.")
        return self


class CartMergeItemRequest(BaseModel):
    """Single guest cart item sent during login cart merge."""

    product_id: UUID
    quantity: Decimal
    substitution_pref: SubstitutionPreference | None = None

    @field_validator("quantity", mode="before")
    @classmethod
    def _validate_quantity(cls, value: object) -> Decimal:
        return _parse_positive_qty(value)


class CartMergeRequest(BaseModel):
    """Payload containing locally held guest cart items to merge into persisted cart."""

    items: list[CartMergeItemRequest] = Field(default_factory=list, max_length=200)


class CartItemWarningCode(StrEnum):
    """Shopper-facing change and availability warnings surfaced during cart hydration."""

    PRICE_CHANGED = "PRICE_CHANGED"
    DEPOSIT_CHANGED = "DEPOSIT_CHANGED"
    TAX_RATE_CHANGED = "TAX_RATE_CHANGED"
    INSUFFICIENT_STOCK = "INSUFFICIENT_STOCK"
    OUT_OF_STOCK = "OUT_OF_STOCK"
    PRODUCT_INACTIVE = "PRODUCT_INACTIVE"


class CartItemWarningResponse(BaseModel):
    """Structured warning attached to a hydrated cart item."""

    code: CartItemWarningCode
    message: str


class CartMergeNoticeCode(StrEnum):
    """Outcomes reported per distinct product during guest cart merge."""

    MERGED = "MERGED"
    CAPPED_TO_STOCK = "CAPPED_TO_STOCK"
    OUT_OF_STOCK_SKIPPED = "OUT_OF_STOCK_SKIPPED"
    PRODUCT_UNAVAILABLE_SKIPPED = "PRODUCT_UNAVAILABLE_SKIPPED"


class CartMergeNoticeResponse(BaseModel):
    """Per-product merge outcome returned alongside the hydrated merged cart."""

    product_id: UUID
    code: CartMergeNoticeCode
    message: str
    requested_quantity: Decimal
    applied_quantity: Decimal


class CartVatBucketResponse(BaseModel):
    """Extracted VAT breakdown grouped by tax rate when store tax rules are confirmed."""

    vat_rate: Decimal
    merchandise_gross_incl_vat: Decimal
    merchandise_net_excl_vat: Decimal
    merchandise_vat_amount: Decimal


class CartItemResponse(BaseModel):
    """Hydrated cart line item combining persisted quantity/snapshots with live product state."""

    id: UUID
    product_id: UUID
    sku: str
    name: str
    slug: str
    brand: str | None
    image_url: str | None
    pricing_unit: PricingUnit
    unit_display_label: str
    quantity: Decimal
    substitution_pref: SubstitutionPreference
    is_active: bool
    available_qty: Decimal = Field(
        description="Advisory available stock (on_hand - reserved); not reserved by cart."
    )
    in_stock: bool
    low_stock: bool
    unit_price_incl_vat: Decimal
    deposit_amount_eur: Decimal
    tax_category: TaxCategorySummaryResponse
    unit_price_snapshot_eur: Decimal = Field(
        description=(
            "Unit price captured when added or when quantity changed; updating only "
            "substitution_pref preserves the prior snapshot."
        )
    )
    deposit_snapshot_eur: Decimal = Field(
        description=(
            "DRS deposit captured when added or when quantity changed; updating only "
            "substitution_pref preserves the prior snapshot."
        )
    )
    tax_rate_snapshot: Decimal = Field(
        description=(
            "VAT rate captured when added or when quantity changed; updating only "
            "substitution_pref preserves the prior snapshot."
        )
    )
    price_changed: bool
    deposit_changed: bool
    tax_rate_changed: bool
    unit_price_delta_eur: Decimal
    insufficient_stock: bool
    warnings: list[CartItemWarningResponse]
    line_subtotal_incl_vat: Decimal
    discount_allocated: Decimal = Decimal("0.00")
    line_deposit_total: Decimal
    line_vat_amount: Decimal | None
    line_total_incl_vat: Decimal


class CartResponse(BaseModel):
    """Hydrated persistent shopping cart with live prices, DRS deposits, and change warnings."""

    id: UUID | None
    customer_id: UUID
    promo_code: str | None = Field(
        default=None,
        description=(
            "Attached promotion code evaluated advisory-style against the current cart; does not "
            "reserve a redemption. Checkout locks the promotion row FOR UPDATE and revalidates."
        ),
    )
    items: list[CartItemResponse]
    item_count: int
    availability_advisory: bool = Field(
        default=True,
        description=(
            "Cart availability checks are advisory and do not reserve stock; checkout "
            "revalidates and reserves inventory under global lock ordering."
        ),
    )
    has_warnings: bool
    has_price_changes: bool
    has_stock_issues: bool
    subtotal_incl_vat: Decimal
    discount_amount: Decimal = Decimal("0.00")
    promo_warning_code: str | None = None
    promo_warning: str | None = None
    deposit_total: Decimal
    vat_total: Decimal | None
    vat_buckets: list[CartVatBucketResponse]
    estimated_total_incl_vat: Decimal
    tax_config_confirmed: bool
    updated_at: datetime | None


class CartMergeResponse(BaseModel):
    """Result of merging guest cart items into the authenticated customer's persisted cart."""

    cart: CartResponse
    notices: list[CartMergeNoticeResponse]
