"""Pydantic request and response schemas for admin catalogue enrichment APIs."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.modules.catalogue.enrichment.models_domain import (
    OFF_PROVIDER_NAME,
    EnrichableFieldName,
    EnrichmentFieldReviewStatus,
    EnrichmentFieldValidationStatus,
    EnrichmentStatus,
    MarketRelevance,
)


class TriggerEnrichmentRequest(BaseModel):
    """Admin request to look up and stage external product enrichment without auto-publishing."""

    product_id: UUID | None = None
    barcode: str | None = Field(default=None, max_length=64)
    provider: str = Field(default=OFF_PROVIDER_NAME, max_length=64)
    refresh: bool = False

    @field_validator("barcode")
    @classmethod
    def _clean_barcode(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @field_validator("provider")
    @classmethod
    def _validate_provider(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized != OFF_PROVIDER_NAME:
            raise ValueError(f"Unsupported enrichment provider '{value}'.")
        return normalized

    @model_validator(mode="after")
    def _require_target(self) -> "TriggerEnrichmentRequest":
        if self.product_id is None and not self.barcode:
            raise ValueError("Either product_id or barcode must be provided.")
        return self


class EnrichmentFieldReviewDecision(BaseModel):
    """Single field decision inside a manager review request."""

    field_name: EnrichableFieldName
    decision: Literal["APPROVE", "REJECT"]


class ReviewEnrichmentRequest(BaseModel):
    """Batch of explicit per-field review decisions."""

    decisions: list[EnrichmentFieldReviewDecision] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def _reject_duplicate_fields(self) -> "ReviewEnrichmentRequest":
        seen: set[EnrichableFieldName] = set()
        for item in self.decisions:
            if item.field_name in seen:
                raise ValueError(f"Duplicate review decision for field '{item.field_name.value}'.")
            seen.add(item.field_name)
        return self


class CatalogueEnrichmentProductSummary(BaseModel):
    """Minimal summary of the linked internal product."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    sku: str
    name: str
    barcode: str | None


class CatalogueEnrichmentFieldResponse(BaseModel):
    """Field-level difference and review state exposed to store managers."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    field_name: EnrichableFieldName
    existing_value: Any
    proposed_value: Any
    validation_status: EnrichmentFieldValidationStatus
    validation_errors: list[str]
    review_status: EnrichmentFieldReviewStatus
    field_metadata: dict[str, Any] | None
    reviewed_by_user_id: UUID | None
    reviewed_at: datetime | None
    applied_at: datetime | None


class CatalogueEnrichmentSummaryResponse(BaseModel):
    """Staged enrichment summary for admin review queue listings."""

    id: UUID
    product_id: UUID | None
    product: CatalogueEnrichmentProductSummary | None
    provider: str
    provider_product_id: str
    barcode: str
    market_relevance: MarketRelevance
    sales_markets_tags: list[str]
    source_countries_raw: str | None
    product_origin_tags: list[str]
    manufacturing_places_raw: str | None
    database_license: str
    database_attribution: str
    status: EnrichmentStatus
    last_error_code: str | None
    last_error_message: str | None
    retry_count: int
    fetched_at: datetime
    reviewed_at: datetime | None
    reviewed_by_user_id: UUID | None
    created_at: datetime
    updated_at: datetime
    pending_field_count: int
    approved_field_count: int
    rejected_field_count: int


class CatalogueEnrichmentDetailResponse(CatalogueEnrichmentSummaryResponse):
    """Detailed enrichment view with field-level comparison records (no raw snapshot)."""

    fields: list[CatalogueEnrichmentFieldResponse]


class CatalogueEnrichmentListResponse(BaseModel):
    """Paginated enrichment review queue."""

    items: list[CatalogueEnrichmentSummaryResponse]
    total: int
    page: int
    page_size: int


class CatalogueEnrichmentListQuery(BaseModel):
    """Validated query parameters for filtering staged enrichment records."""

    status: EnrichmentStatus | None = None
    provider: str | None = Field(default=None, max_length=64)
    market_relevance: MarketRelevance | None = None
    product_id: UUID | None = None
    search: str | None = Field(default=None, max_length=120)
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=100)
