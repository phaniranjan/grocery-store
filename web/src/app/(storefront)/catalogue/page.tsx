import type { Metadata } from "next";
import { StorefrontCatalogueBrowser } from "@/components/storefront/storefront-catalogue-browser";
import {
  DEFAULT_CATALOGUE_PAGE_SIZE,
  fetchCategoryTree,
  fetchPublicProducts,
  isValidUuid,
  normalizeSortOrder,
  parseNonNegativeInt,
} from "@/lib/catalogue/api";
import type { CategoryTreeNode, StorefrontProductListResponse } from "@/lib/catalogue/types";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Browse Catalogue",
};

interface CataloguePageSearchParams {
  q?: string | string[];
  category_id?: string | string[];
  dietary?: string | string[];
  in_stock_only?: string | string[];
  sort?: string | string[];
  offset?: string | string[];
}

function firstParam(value: string | string[] | undefined): string {
  if (Array.isArray(value)) {
    return value[0] ?? "";
  }
  return value ?? "";
}

function listParam(value: string | string[] | undefined): string[] {
  const raw = Array.isArray(value) ? value : value ? [value] : [];
  return raw
    .flatMap((entry) => entry.split(","))
    .map((entry) => entry.trim())
    .filter(Boolean);
}

export default async function CataloguePage({
  searchParams,
}: {
  searchParams?: Promise<CataloguePageSearchParams>;
}) {
  const resolved = searchParams ? await searchParams : {};
  const q = firstParam(resolved.q).trim();
  const rawCategoryId = firstParam(resolved.category_id).trim();
  const categoryId = isValidUuid(rawCategoryId) ? rawCategoryId : null;
  const dietary = listParam(resolved.dietary);
  const inStockOnly = firstParam(resolved.in_stock_only) === "true";
  const sort = normalizeSortOrder(firstParam(resolved.sort));
  const offset = parseNonNegativeInt(firstParam(resolved.offset), 0);

  const [categoriesResult, productsResult] = await Promise.allSettled([
    fetchCategoryTree(),
    fetchPublicProducts({
      q: q || undefined,
      categoryId: categoryId ?? undefined,
      dietary,
      inStockOnly,
      sort,
      limit: DEFAULT_CATALOGUE_PAGE_SIZE,
      offset,
    }),
  ]);

  const initialCategories: CategoryTreeNode[] =
    categoriesResult.status === "fulfilled" ? categoriesResult.value : [];

  const initialProducts: StorefrontProductListResponse =
    productsResult.status === "fulfilled"
      ? productsResult.value
      : { items: [], total: 0, limit: DEFAULT_CATALOGUE_PAGE_SIZE, offset };

  const initialError =
    productsResult.status === "rejected"
      ? "Catalogue service is temporarily unavailable. Please try again shortly."
      : null;

  return (
    <StorefrontCatalogueBrowser
      initialCategories={initialCategories}
      initialProducts={initialProducts}
      initialQuery={{
        q,
        categoryId,
        dietary,
        inStockOnly,
        sort,
        offset,
      }}
      initialError={initialError}
    />
  );
}
