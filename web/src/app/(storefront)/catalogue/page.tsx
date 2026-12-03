import type { Metadata } from "next";
import { StorefrontCatalogueBrowser } from "@/components/storefront/storefront-catalogue-browser";
import {
  DEFAULT_CATALOGUE_PAGE_SIZE,
  fetchCategoryTree,
  fetchPublicProducts,
} from "@/lib/catalogue/api";
import { parseCatalogueSearchParams } from "@/lib/catalogue/query";
import type { CategoryTreeNode, StorefrontProductListResponse } from "@/lib/catalogue/types";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Browse Catalogue",
};

type CataloguePageSearchParams = {
  q?: string | string[];
  category_id?: string | string[];
  dietary?: string | string[];
  in_stock_only?: string | string[];
  sort?: string | string[];
  offset?: string | string[];
};

export default async function CataloguePage({
  searchParams,
}: {
  searchParams?: Promise<CataloguePageSearchParams>;
}) {
  const resolved = searchParams ? await searchParams : {};
  const parsedQuery = parseCatalogueSearchParams(resolved);

  const [categoriesResult, productsResult] = await Promise.allSettled([
    fetchCategoryTree(),
    fetchPublicProducts({
      q: parsedQuery.q || undefined,
      categoryId: parsedQuery.categoryId ?? undefined,
      dietary: parsedQuery.dietary,
      inStockOnly: parsedQuery.inStockOnly,
      sort: parsedQuery.sort,
      limit: DEFAULT_CATALOGUE_PAGE_SIZE,
      offset: parsedQuery.offset,
    }),
  ]);

  const initialCategories: CategoryTreeNode[] =
    categoriesResult.status === "fulfilled" ? categoriesResult.value : [];

  const initialProducts: StorefrontProductListResponse =
    productsResult.status === "fulfilled"
      ? productsResult.value
      : { items: [], total: 0, limit: DEFAULT_CATALOGUE_PAGE_SIZE, offset: parsedQuery.offset };

  const initialError =
    productsResult.status === "rejected"
      ? "Catalogue service is temporarily unavailable. Please try again shortly."
      : null;

  return (
    <StorefrontCatalogueBrowser
      initialCategories={initialCategories}
      initialProducts={initialProducts}
      initialQuery={parsedQuery}
      initialError={initialError}
    />
  );
}
