import type { components } from "@/lib/api/generated/schema";

export type CategoryResponse = components["schemas"]["CategoryResponse"];
export type CategoryTreeNode = components["schemas"]["CategoryTreeNodeResponse"];
export type CategoryCreateRequest = components["schemas"]["CategoryCreateRequest"];
export type CategoryUpdateRequest = components["schemas"]["CategoryUpdateRequest"];

export type ProductResponse = components["schemas"]["ProductResponse"];
export type ProductListResponse = components["schemas"]["ProductListResponse"];
export type ProductCreateRequest = components["schemas"]["ProductCreateRequest"];
export type ProductUpdateRequest = components["schemas"]["ProductUpdateRequest"];
export type PricingUnit = components["schemas"]["PricingUnit"];
export type ProductSortOrder = components["schemas"]["ProductSortOrder"];

export type TaxCategoryResponse = components["schemas"]["TaxCategoryResponse"];
export type TaxCategoryCreateRequest = components["schemas"]["TaxCategoryCreateRequest"];
export type TaxCategoryUpdateRequest = components["schemas"]["TaxCategoryUpdateRequest"];
export type ProductPriceUpdateRequest = components["schemas"]["ProductPriceUpdateRequest"];

export type CatalogueEnrichmentSummaryResponse =
  components["schemas"]["CatalogueEnrichmentSummaryResponse"];
export type CatalogueEnrichmentDetailResponse =
  components["schemas"]["CatalogueEnrichmentDetailResponse"];
export type CatalogueEnrichmentListResponse =
  components["schemas"]["CatalogueEnrichmentListResponse"];
export type CatalogueEnrichmentFieldResponse =
  components["schemas"]["CatalogueEnrichmentFieldResponse"];
export type EnrichmentStatus = components["schemas"]["EnrichmentStatus"];
export type EnrichmentFieldValidationStatus =
  components["schemas"]["EnrichmentFieldValidationStatus"];
export type EnrichmentFieldReviewStatus = components["schemas"]["EnrichmentFieldReviewStatus"];
export type MarketRelevance = components["schemas"]["MarketRelevance"];
export type EnrichableFieldName = components["schemas"]["EnrichableFieldName"];
export type TriggerEnrichmentRequest = components["schemas"]["TriggerEnrichmentRequest"];
export type ReviewEnrichmentRequest = components["schemas"]["ReviewEnrichmentRequest"];
export type EnrichmentFieldReviewDecision = components["schemas"]["EnrichmentFieldReviewDecision"];
