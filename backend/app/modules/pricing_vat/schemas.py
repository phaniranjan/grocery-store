import re
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.money import ZERO_EUR, quantize_eur, to_decimal
from app.modules.pricing_vat.models import DeliveryVatMode, VatRoundingMode

_RATE_QUANT = Decimal("0.0001")
_CODE_PATTERN = re.compile(r"^[A-Z0-9_]{1,32}$")
_EIRCODE_PREFIX_PATTERN = re.compile(r"^[A-Z0-9]{1,10}$")


def _parse_non_negative_eur(value: object) -> Decimal:
    if isinstance(value, float):
        raise ValueError("Binary float values are forbidden for EUR amounts.")
    if not isinstance(value, (Decimal, int, str)) or isinstance(value, bool):
        raise ValueError("EUR amount must be a decimal string, Decimal, or integer.")
    amount = quantize_eur(to_decimal(value))
    if amount < ZERO_EUR:
        raise ValueError("EUR amount must be non-negative.")
    return amount


def _parse_vat_rate(value: object) -> Decimal:
    if isinstance(value, float):
        raise ValueError("Binary float values are forbidden for VAT rates.")
    if not isinstance(value, (Decimal, int, str)) or isinstance(value, bool):
        raise ValueError("VAT rate must be a decimal string, Decimal, or integer.")
    rate = to_decimal(value).quantize(_RATE_QUANT, rounding=ROUND_HALF_UP)
    if rate < Decimal("0.0000") or rate > Decimal("1.0000"):
        raise ValueError("VAT rate must be between 0.0000 and 1.0000.")
    return rate


def _normalize_code(value: str) -> str:
    normalized = value.strip().upper()
    if not _CODE_PATTERN.fullmatch(normalized):
        raise ValueError("Code must contain 1-32 uppercase letters, digits, or underscores.")
    return normalized


def _strip_required(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError("Value must not be blank.")
    return stripped


class TaxCategoryCreateRequest(BaseModel):
    """Admin payload for creating a configurable VAT category."""

    code: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=100)
    rate: Decimal
    is_active: bool = True

    @field_validator("code")
    @classmethod
    def _validate_code(cls, value: str) -> str:
        return _normalize_code(value)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _strip_required(value)

    @field_validator("rate", mode="before")
    @classmethod
    def _validate_rate(cls, value: object) -> Decimal:
        return _parse_vat_rate(value)


class TaxCategoryUpdateRequest(BaseModel):
    """Admin partial update payload for an existing VAT category."""

    code: str | None = Field(default=None, min_length=1, max_length=32)
    name: str | None = Field(default=None, min_length=1, max_length=100)
    rate: Decimal | None = None
    is_active: bool | None = None

    @field_validator("code")
    @classmethod
    def _validate_code(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _normalize_code(value)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _strip_required(value)

    @field_validator("rate", mode="before")
    @classmethod
    def _validate_rate(cls, value: object) -> Decimal | None:
        if value is None:
            return None
        return _parse_vat_rate(value)

    @model_validator(mode="after")
    def _require_non_empty_and_non_null_fields(self) -> "TaxCategoryUpdateRequest":
        if not self.model_fields_set:
            raise ValueError("At least one tax category field must be provided.")
        for field_name in ("code", "name", "rate", "is_active"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null.")
        return self


class TaxCategoryResponse(BaseModel):
    """Serialized VAT category configuration."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    code: str
    name: str
    rate: Decimal
    is_active: bool


class ProductPriceUpdateRequest(BaseModel):
    """Store manager payload updating retail price, DRS deposit, and VAT category."""

    unit_price_incl_vat: Decimal
    compare_at_price: Decimal | None = None
    deposit_amount_eur: Decimal = Decimal("0.00")
    tax_category_id: UUID

    @field_validator("unit_price_incl_vat", "deposit_amount_eur", mode="before")
    @classmethod
    def _validate_required_eur(cls, value: object) -> Decimal:
        return _parse_non_negative_eur(value)

    @field_validator("compare_at_price", mode="before")
    @classmethod
    def _validate_optional_eur(cls, value: object) -> Decimal | None:
        if value is None:
            return None
        return _parse_non_negative_eur(value)


class StoreSettingsUpdateRequest(BaseModel):
    """Admin partial update payload for commercial fees and VAT configuration."""

    store_name: str | None = Field(default=None, min_length=1, max_length=150)
    min_order_eur: Decimal | None = None
    delivery_fee_eur: Decimal | None = None
    free_delivery_threshold_eur: Decimal | None = None
    collection_fee_eur: Decimal | None = None
    delivery_vat_mode: DeliveryVatMode | None = None
    vat_rounding_mode: VatRoundingMode | None = None
    tax_config_confirmed: bool | None = None
    allowed_eircode_prefixes: list[str] | None = None

    @field_validator("store_name")
    @classmethod
    def _validate_store_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _strip_required(value)

    @field_validator(
        "min_order_eur",
        "delivery_fee_eur",
        "free_delivery_threshold_eur",
        "collection_fee_eur",
        mode="before",
    )
    @classmethod
    def _validate_eur_fields(cls, value: object) -> Decimal | None:
        if value is None:
            return None
        return _parse_non_negative_eur(value)

    @field_validator("allowed_eircode_prefixes")
    @classmethod
    def _validate_eircode_prefixes(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in value:
            prefix = raw.strip().upper().replace(" ", "")
            if not prefix or not _EIRCODE_PREFIX_PATTERN.fullmatch(prefix):
                raise ValueError("Each Eircode prefix must be 1-10 alphanumeric characters.")
            if prefix not in seen:
                seen.add(prefix)
                cleaned.append(prefix)
        return cleaned

    @model_validator(mode="after")
    def _validate_patch_semantics(self) -> "StoreSettingsUpdateRequest":
        if not self.model_fields_set:
            raise ValueError("At least one store settings field must be provided.")
        non_nullable = (
            "store_name",
            "min_order_eur",
            "delivery_fee_eur",
            "collection_fee_eur",
            "tax_config_confirmed",
            "allowed_eircode_prefixes",
        )
        for field_name in non_nullable:
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null.")
        return self


class StoreSettingsResponse(BaseModel):
    """Serialized singleton store commercial and tax settings."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    store_name: str
    min_order_eur: Decimal
    delivery_fee_eur: Decimal
    free_delivery_threshold_eur: Decimal | None
    collection_fee_eur: Decimal
    delivery_vat_mode: DeliveryVatMode | None
    vat_rounding_mode: VatRoundingMode | None
    tax_config_confirmed: bool
    tax_confirmed_at: datetime | None
    allowed_eircode_prefixes: list[str]
    updated_at: datetime
