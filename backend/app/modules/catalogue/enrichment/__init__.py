"""External catalogue enrichment provider, barcode validation, and normalization package."""

from app.modules.catalogue.enrichment.barcode import (
    BarcodeFormat,
    NormalizedBarcode,
    barcodes_match,
    normalize_and_validate_barcode,
)
from app.modules.catalogue.enrichment.models_domain import (
    DEFAULT_ALLOWED_EXTERNAL_IMAGE_HOSTS,
    DEFAULT_ALLOWED_IMAGE_LICENSES,
    OFF_DATABASE_ATTRIBUTION,
    OFF_DATABASE_LICENSE,
    OFF_PROVIDER_NAME,
    EnrichableFieldName,
    EnrichmentFieldReviewStatus,
    EnrichmentFieldValidationStatus,
    EnrichmentStatus,
    ExternalCatalogueProduct,
    ExternalImageCandidate,
    MarketRelevance,
    NormalizedFieldResult,
    StagedFieldProposal,
)
from app.modules.catalogue.enrichment.normalizer import (
    InternalProductSnapshot,
    build_enrichment_field_diffs,
    classify_irish_market_relevance,
    normalize_openfoodfacts_product,
)
from app.modules.catalogue.enrichment.provider import (
    CatalogueEnrichmentProvider,
    OpenFoodFactsProvider,
    ProviderLookupOutcome,
    ProviderLookupResult,
)

__all__ = [
    "DEFAULT_ALLOWED_EXTERNAL_IMAGE_HOSTS",
    "DEFAULT_ALLOWED_IMAGE_LICENSES",
    "OFF_DATABASE_ATTRIBUTION",
    "OFF_DATABASE_LICENSE",
    "OFF_PROVIDER_NAME",
    "BarcodeFormat",
    "CatalogueEnrichmentProvider",
    "EnrichableFieldName",
    "EnrichmentFieldReviewStatus",
    "EnrichmentFieldValidationStatus",
    "EnrichmentStatus",
    "ExternalCatalogueProduct",
    "ExternalImageCandidate",
    "InternalProductSnapshot",
    "MarketRelevance",
    "NormalizedBarcode",
    "NormalizedFieldResult",
    "OpenFoodFactsProvider",
    "ProviderLookupOutcome",
    "ProviderLookupResult",
    "StagedFieldProposal",
    "barcodes_match",
    "build_enrichment_field_diffs",
    "classify_irish_market_relevance",
    "normalize_and_validate_barcode",
    "normalize_openfoodfacts_product",
]
