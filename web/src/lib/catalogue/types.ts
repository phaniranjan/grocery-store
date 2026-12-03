import type { components } from "@/lib/api/generated/schema";

export type CategoryNode = components["schemas"]["CategoryResponse"];
export type CategoryTreeNode = components["schemas"]["CategoryTreeNodeResponse"];
export type StorefrontProduct = components["schemas"]["ProductResponse"];
export type StorefrontProductListResponse = components["schemas"]["ProductListResponse"];
export type ProductSortOrder = components["schemas"]["ProductSortOrder"];
export type TaxCategorySummary = components["schemas"]["TaxCategorySummaryResponse"];
export type PricingUnit = components["schemas"]["PricingUnit"];

export interface StorefrontProductQuery {
  q?: string | undefined;
  categoryId?: string | undefined;
  dietary?: string[] | undefined;
  inStockOnly?: boolean | undefined;
  sort?: ProductSortOrder | undefined;
  limit?: number | undefined;
  offset?: number | undefined;
}
