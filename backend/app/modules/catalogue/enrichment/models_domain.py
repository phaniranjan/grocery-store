"""Domain types, enums, and licensing constants for external catalogue enrichment."""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

OFF_PROVIDER_NAME = "openfoodfacts"
OFF_DATABASE_LICENSE = "ODbL-1.0"
OFF_DATABASE_ATTRIBUTION = "© Open Food Facts contributors (Open Database License v1.0)"
DEFAULT_ALLOWED_EXTERNAL_IMAGE_HOSTS: frozenset[str] = frozenset({"images.openfoodfacts.org"})
DEFAULT_ALLOWED_IMAGE_LICENSES: frozenset[str] = frozenset(
    {"cc-by-sa-3.0", "cc-by-sa-4.0", "cc-by-4.0", "cc-by-3.0", "cc0-1.0", "cc0"}
)


class MarketRelevance(StrEnum):
    """Explicit retail market relevance derived strictly from declared sales countries."""

    IRISH_MARKET = "IRISH_MARKET"
    UK_AND_COMMON_MARKET = "UK_AND_COMMON_MARKET"
    NON_IRISH_KNOWN = "NON_IRISH_KNOWN"
    UNKNOWN = "UNKNOWN"


class EnrichableFieldName(StrEnum):
    """Strict allowlist of internal product fields eligible for enrichment staging."""

    NAME = "name"
    BRAND = "brand"
    DESCRIPTION = "description"
    INGREDIENTS_TEXT = "ingredients_text"
    ALLERGENS = "allergens"
    DIETARY_TAGS = "dietary_tags"
    NUTRITION_INFO = "nutrition_info"
    IMAGE = "image"


class EnrichmentFieldValidationStatus(StrEnum):
    """Validation outcome for an externally sourced field value."""

    VALID = "VALID"
    INVALID = "INVALID"
    MISSING = "MISSING"
    UNAVAILABLE = "UNAVAILABLE"


class EnrichmentFieldReviewStatus(StrEnum):
    """Administrator review state for an individual staged enrichment field."""

    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    INVALID = "INVALID"


class EnrichmentStatus(StrEnum):
    """Lifecycle status of a staged external enrichment record."""

    PENDING = "PENDING"
    PARTIALLY_APPROVED = "PARTIALLY_APPROVED"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    SUPERSEDED = "SUPERSEDED"
    FAILED = "FAILED"
    RETRYING = "RETRYING"


@dataclass(frozen=True, slots=True)
class ExternalImageCandidate:
    """Normalized image reference and explicit licensing/attribution metadata."""

    url: str
    host: str
    license_id: str | None
    attribution: str | None


@dataclass(frozen=True, slots=True)
class NormalizedFieldResult:
    """Normalized proposed field value paired with validation diagnostics."""

    value: Any
    validation_status: EnrichmentFieldValidationStatus
    validation_errors: tuple[str, ...] = ()
    metadata: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class ExternalCatalogueProduct:
    """Normalized representation of a product retrieved from an external catalogue provider."""

    provider: str
    provider_product_id: str
    barcode: str
    database_license: str
    database_attribution: str
    market_relevance: MarketRelevance
    sales_markets_tags: list[str]
    source_countries_raw: str | None
    product_origin_tags: list[str]
    manufacturing_places_raw: str | None
    field_results: dict[EnrichableFieldName, NormalizedFieldResult] = field(default_factory=dict)
    image_candidate: ExternalImageCandidate | None = None

    @property
    def name(self) -> str | None:
        val = self._valid_value(EnrichableFieldName.NAME)
        return val if isinstance(val, str) else None

    @property
    def brand(self) -> str | None:
        val = self._valid_value(EnrichableFieldName.BRAND)
        return val if isinstance(val, str) else None

    @property
    def description(self) -> str | None:
        val = self._valid_value(EnrichableFieldName.DESCRIPTION)
        return val if isinstance(val, str) else None

    @property
    def ingredients_text(self) -> str | None:
        val = self._valid_value(EnrichableFieldName.INGREDIENTS_TEXT)
        return val if isinstance(val, str) else None

    @property
    def allergens(self) -> list[str] | None:
        val = self._valid_value(EnrichableFieldName.ALLERGENS)
        return val if isinstance(val, list) else None

    @property
    def dietary_tags(self) -> list[str] | None:
        val = self._valid_value(EnrichableFieldName.DIETARY_TAGS)
        return val if isinstance(val, list) else None

    @property
    def nutrition_info(self) -> dict[str, Any] | None:
        val = self._valid_value(EnrichableFieldName.NUTRITION_INFO)
        return val if isinstance(val, dict) else None

    def _valid_value(self, field_name: EnrichableFieldName) -> Any:
        result = self.field_results.get(field_name)
        if result is None or result.validation_status != EnrichmentFieldValidationStatus.VALID:
            return None
        return result.value


@dataclass(frozen=True, slots=True)
class StagedFieldProposal:
    """Field-level staging proposal pairing current internal value with external proposal."""

    field_name: EnrichableFieldName
    existing_value: Any
    proposed_value: Any
    validation_status: EnrichmentFieldValidationStatus
    validation_errors: tuple[str, ...]
    review_status: EnrichmentFieldReviewStatus
    field_metadata: dict[str, Any] | None = None
