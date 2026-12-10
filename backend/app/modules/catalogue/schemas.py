import re
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.money import ZERO_EUR, quantize_eur, to_decimal
from app.modules.catalogue.models import PricingUnit

_QTY_QUANT = Decimal("0.001")
_SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def _strip_required(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError("Value must not be blank.")
    return stripped


def _strip_optional(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _validate_slug(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip().lower()
    if not normalized or not _SLUG_PATTERN.fullmatch(normalized):
        raise ValueError("Slug must contain lowercase alphanumeric words separated by hyphens.")
    return normalized


def _parse_non_negative_eur(value: object) -> Decimal:
    if isinstance(value, float):
        raise ValueError("Binary float values are forbidden for EUR amounts.")
    if not isinstance(value, (Decimal, int, str)) or isinstance(value, bool):
        raise ValueError("EUR amount must be a decimal string, Decimal, or integer.")
    amount = quantize_eur(to_decimal(value))
    if amount < ZERO_EUR:
        raise ValueError("EUR amount must be non-negative.")
    return amount


def _parse_non_negative_qty(value: object) -> Decimal:
    if isinstance(value, float):
        raise ValueError("Binary float values are forbidden for inventory quantities.")
    if not isinstance(value, (Decimal, int, str)) or isinstance(value, bool):
        raise ValueError("Quantity must be a decimal string, Decimal, or integer.")
    qty = to_decimal(value).quantize(_QTY_QUANT, rounding=ROUND_HALF_UP)
    if qty < Decimal("0.000"):
        raise ValueError("Quantity must be non-negative.")
    return qty


def _normalize_tag_list(tags: list[str]) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in tags:
        cleaned = raw.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            normalized.append(cleaned)
    return normalized


class ProductSortOrder(StrEnum):
    """Supported storefront product sort keys."""

    RELEVANCE = "relevance"
    NAME_ASC = "name_asc"
    PRICE_ASC = "price_asc"
    PRICE_DESC = "price_desc"
    NEWEST = "newest"


class CategoryCreateRequest(BaseModel):
    """Payload for creating a root department or child category."""

    name: str = Field(min_length=1, max_length=120)
    slug: str | None = Field(default=None, max_length=140)
    parent_id: UUID | None = None
    image_url: str | None = Field(default=None, max_length=1000)
    sort_order: int = 0
    is_active: bool = True

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _strip_required(value)

    @field_validator("slug")
    @classmethod
    def _normalize_slug(cls, value: str | None) -> str | None:
        return _validate_slug(value)

    @field_validator("image_url")
    @classmethod
    def _normalize_image(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class CategoryUpdateRequest(BaseModel):
    """Partial update payload for an existing product category."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    slug: str | None = Field(default=None, max_length=140)
    parent_id: UUID | None = None
    image_url: str | None = Field(default=None, max_length=1000)
    sort_order: int | None = None
    is_active: bool | None = None

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _strip_required(value)

    @field_validator("slug")
    @classmethod
    def _normalize_slug(cls, value: str | None) -> str | None:
        return _validate_slug(value)

    @field_validator("image_url")
    @classmethod
    def _normalize_image(cls, value: str | None) -> str | None:
        return _strip_optional(value)

    @model_validator(mode="after")
    def _require_non_empty_patch(self) -> "CategoryUpdateRequest":
        if not self.model_fields_set:
            raise ValueError("At least one category field must be provided.")
        return self


class CategoryResponse(BaseModel):
    """Serialized category entity."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    parent_id: UUID | None
    name: str
    slug: str
    image_url: str | None
    sort_order: int
    is_active: bool
    created_at: datetime


class CategoryTreeNodeResponse(CategoryResponse):
    """Two-level nested category node for storefront navigation."""

    children: list[CategoryResponse] = Field(default_factory=list)


class TaxCategorySummaryResponse(BaseModel):
    """Compact configured Irish VAT badge attached to product responses."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    code: str
    name: str
    rate: Decimal


class ProductCreateRequest(BaseModel):
    """Admin payload for creating a grocery product alongside its initial stock record."""

    category_id: UUID
    tax_category_id: UUID
    sku: str = Field(min_length=1, max_length=64)
    barcode: str | None = Field(default=None, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    slug: str | None = Field(default=None, max_length=220)
    brand: str | None = Field(default=None, max_length=120)
    description: str | None = None
    pricing_unit: PricingUnit = PricingUnit.UNIT
    unit_display_label: str = Field(min_length=1, max_length=64)
    estimated_weight_grams: int | None = Field(default=None, gt=0)
    unit_price_incl_vat: Decimal
    compare_at_price: Decimal | None = None
    deposit_amount_eur: Decimal = Decimal("0.00")
    allergens: list[str] = Field(default_factory=list)
    dietary_tags: list[str] = Field(default_factory=list)
    image_url: str | None = Field(default=None, max_length=1000)
    is_age_restricted: bool = False
    is_active: bool = True
    initial_stock_qty: Decimal = Decimal("0.000")
    low_stock_threshold: Decimal = Decimal("5.000")

    @field_validator("sku", "name", "unit_display_label")
    @classmethod
    def _validate_required_strings(cls, value: str) -> str:
        return _strip_required(value)

    @field_validator("barcode", "brand", "description", "image_url")
    @classmethod
    def _normalize_optional_strings(cls, value: str | None) -> str | None:
        return _strip_optional(value)

    @field_validator("slug")
    @classmethod
    def _normalize_slug(cls, value: str | None) -> str | None:
        return _validate_slug(value)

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

    @field_validator("initial_stock_qty", "low_stock_threshold", mode="before")
    @classmethod
    def _validate_quantities(cls, value: object) -> Decimal:
        return _parse_non_negative_qty(value)

    @field_validator("allergens", "dietary_tags")
    @classmethod
    def _clean_tags(cls, value: list[str]) -> list[str]:
        return _normalize_tag_list(value)

    @model_validator(mode="after")
    def _validate_kg_estimated_weight(self) -> "ProductCreateRequest":
        if self.pricing_unit == PricingUnit.KG and (
            self.estimated_weight_grams is None or self.estimated_weight_grams <= 0
        ):
            raise ValueError("estimated_weight_grams > 0 is required when pricing_unit is KG.")
        return self


class ProductUpdateRequest(BaseModel):
    """Partial admin update payload for product metadata and active status."""

    category_id: UUID | None = None
    barcode: str | None = Field(default=None, max_length=64)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    slug: str | None = Field(default=None, max_length=220)
    brand: str | None = Field(default=None, max_length=120)
    description: str | None = None
    pricing_unit: PricingUnit | None = None
    unit_display_label: str | None = Field(default=None, min_length=1, max_length=64)
    estimated_weight_grams: int | None = Field(default=None, gt=0)
    allergens: list[str] | None = None
    dietary_tags: list[str] | None = None
    image_url: str | None = Field(default=None, max_length=1000)
    is_age_restricted: bool | None = None
    is_active: bool | None = None

    @field_validator("name", "unit_display_label")
    @classmethod
    def _validate_required_strings(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _strip_required(value)

    @field_validator("barcode", "brand", "description", "image_url")
    @classmethod
    def _normalize_optional_strings(cls, value: str | None) -> str | None:
        return _strip_optional(value)

    @field_validator("slug")
    @classmethod
    def _normalize_slug(cls, value: str | None) -> str | None:
        return _validate_slug(value)

    @field_validator("allergens", "dietary_tags")
    @classmethod
    def _clean_tags(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return _normalize_tag_list(value)

    @model_validator(mode="after")
    def _require_non_empty_patch(self) -> "ProductUpdateRequest":
        if not self.model_fields_set:
            raise ValueError("At least one product field must be provided.")
        return self


class ProductResponse(BaseModel):
    """Serialized product detail with tax badge and live stock availability."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    category_id: UUID
    tax_category_id: UUID
    tax_category: TaxCategorySummaryResponse
    sku: str
    barcode: str | None
    name: str
    slug: str
    brand: str | None
    description: str | None
    pricing_unit: PricingUnit
    unit_display_label: str
    estimated_weight_grams: int | None
    unit_price_incl_vat: Decimal
    compare_at_price: Decimal | None
    deposit_amount_eur: Decimal
    allergens: list[str]
    dietary_tags: list[str]
    ingredients_text: str | None = None
    nutrition_info: dict[str, Any] | None = None
    image_url: str | None
    is_age_restricted: bool
    is_active: bool
    available_qty: Decimal
    in_stock: bool
    low_stock: bool
    created_at: datetime
    updated_at: datetime


class ProductListQuery(BaseModel):
    """Validated storefront search and filter query parameters."""

    q: str | None = Field(default=None, max_length=200)
    category_id: UUID | None = None
    dietary: list[str] = Field(default_factory=list)
    in_stock_only: bool = False
    sort: ProductSortOrder = ProductSortOrder.RELEVANCE
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


class ProductListResponse(BaseModel):
    """Paginated storefront product listing response."""

    items: list[ProductResponse]
    total: int
    limit: int
    offset: int
