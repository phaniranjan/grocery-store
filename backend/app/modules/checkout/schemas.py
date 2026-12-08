from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from app.modules.catalogue.models import PricingUnit
from app.modules.customers.models import SubstitutionPreference
from app.modules.orders.models import OrderStatus
from app.modules.payments.models import PaymentStatus
from app.modules.promotions.calculator import normalize_promo_code
from app.modules.slots.models import FulfilmentType


class _BaseCheckoutRequest(BaseModel):
    fulfilment_type: FulfilmentType
    slot_id: UUID
    address_id: UUID | None = None
    promo_code: str | None = Field(default=None, max_length=40)
    loyalty_points_to_redeem: int = Field(default=0, ge=0, le=1000000)
    customer_notes: str | None = Field(default=None, max_length=500)

    @field_validator("promo_code")
    @classmethod
    def _normalize_optional_promo(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = normalize_promo_code(value)
        return normalized or None

    @field_validator("customer_notes")
    @classmethod
    def _normalize_optional_notes(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @model_validator(mode="after")
    def _validate_fulfilment_address(self) -> "_BaseCheckoutRequest":
        if self.fulfilment_type == FulfilmentType.DELIVERY and self.address_id is None:
            raise ValueError("address_id is required when fulfilment_type is DELIVERY.")
        if self.fulfilment_type == FulfilmentType.COLLECTION and self.address_id is not None:
            raise ValueError("address_id must be omitted when fulfilment_type is COLLECTION.")
        return self


class CheckoutPreviewRequest(_BaseCheckoutRequest):
    """Customer request payload to validate checkout preconditions and quote totals."""


class CheckoutConfirmRequest(_BaseCheckoutRequest):
    """Customer request payload to create a PENDING_PAYMENT order and lock holds."""


class CheckoutPaymentConfigResponse(BaseModel):
    """Non-secret runtime checkout payment configuration exposed to authenticated clients."""

    payment_mode: Literal["STRIPE", "LOCAL_SIMULATED", "UNCONFIGURED"]
    stripe_publishable_key: str | None = None
    local_simulation_enabled: bool = False


class CheckoutLinePreviewResponse(BaseModel):
    """Priced checkout line summary including VAT extraction, promo split, and DRS deposit."""

    product_id: UUID
    sku: str
    name: str
    pricing_unit: PricingUnit
    unit_display_label: str
    ordered_qty: Decimal
    unit_price_incl_vat: Decimal
    merchandise_gross_incl_vat: Decimal
    discount_allocated: Decimal
    discounted_merchandise_incl_vat: Decimal
    vat_rate: Decimal
    vat_amount: Decimal
    unit_deposit_eur: Decimal
    deposit_amount: Decimal
    line_total: Decimal
    substitution_pref: SubstitutionPreference


class CheckoutVatBucketResponse(BaseModel):
    """Extracted VAT breakdown grouped by configured VAT rate."""

    vat_rate: Decimal
    merchandise_gross_incl_vat: Decimal
    merchandise_net_excl_vat: Decimal
    merchandise_vat_amount: Decimal


class CheckoutPreviewResponse(BaseModel):
    """Authoritative checkout preview calculated from live catalogue, tax, promo, and slot rules."""

    fulfilment_type: FulfilmentType
    slot_id: UUID
    address_id: UUID | None = None
    normalized_eircode: str | None = None
    promo_code: str | None = None
    items: list[CheckoutLinePreviewResponse]
    vat_buckets: list[CheckoutVatBucketResponse]
    subtotal_incl_vat: Decimal
    discount_amount: Decimal
    loyalty_points_to_redeem: int = 0
    loyalty_discount_amount: Decimal = Decimal("0.00")
    loyalty_available_points: int = 0
    loyalty_max_redeemable_points: int = 0
    estimated_points_earned: int = 0
    loyalty_program_enabled: bool = True
    delivery_fee_incl_vat: Decimal
    delivery_fee_vat: Decimal
    deposit_total: Decimal
    vat_total: Decimal
    total_amount: Decimal
    tax_config_confirmed: bool
    min_order_eur: Decimal
    meets_min_order: bool
    free_delivery_applied: bool


class CheckoutConfirmResponse(BaseModel):
    """Confirmed Phase A/B/C checkout output returning persisted order and payment intent."""

    order_id: UUID
    order_number: str
    status: OrderStatus
    fulfilment_type: FulfilmentType
    slot_id: UUID
    address_id: UUID | None = None
    normalized_eircode: str | None = None
    pickup_code: str | None = None
    promo_code: str | None = None
    subtotal_incl_vat: Decimal
    discount_amount: Decimal
    loyalty_points_redeemed: int = 0
    loyalty_discount_amount: Decimal = Decimal("0.00")
    estimated_points_earned: int = 0
    delivery_fee_incl_vat: Decimal
    delivery_fee_vat: Decimal
    deposit_total: Decimal
    vat_total: Decimal
    total_amount: Decimal
    payment_intent_id: str
    client_secret: str
    payment_status: PaymentStatus
    reservation_expires_at: datetime
    created_at: datetime
