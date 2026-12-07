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
