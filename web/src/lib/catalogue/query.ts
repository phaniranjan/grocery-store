import type { ProductSortOrder } from "@/lib/catalogue/types";

export const DEFAULT_CATALOGUE_PAGE_SIZE = 24;

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export const VALID_SORT_ORDERS: ReadonlySet<string> = new Set([
  "relevance",
  "name_asc",
  "price_asc",
  "price_desc",
  "newest",
]);

export interface CatalogueBrowserQueryState {
  q: string;
  categoryId: string | null;
  dietary: string[];
  inStockOnly: boolean;
  sort: ProductSortOrder;
  offset: number;
}

export type CatalogueSearchParamInput =
  | URLSearchParams
  | Record<string, string | string[] | undefined>;

export function isValidUuid(value: string | undefined | null): value is string {
  return typeof value === "string" && UUID_PATTERN.test(value.trim());
}

export function normalizeSortOrder(value: string | undefined | null): ProductSortOrder {
  if (value && VALID_SORT_ORDERS.has(value)) {
    return value as ProductSortOrder;
  }
  return "relevance";
}

export function parseNonNegativeInt(raw: string | null | undefined, fallback: number): number {
  if (!raw) {
    return fallback;
  }
  const parsed = Number.parseInt(raw, 10);
  if (!Number.isFinite(parsed) || parsed < 0) {
    return fallback;
  }
  return parsed;
}

function getParamFirst(input: CatalogueSearchParamInput, key: string): string {
  if (input instanceof URLSearchParams) {
    return input.get(key) ?? "";
  }
  const value = input[key];
  if (Array.isArray(value)) {
    return value[0] ?? "";
  }
  return value ?? "";
}

function getParamList(input: CatalogueSearchParamInput, key: string): string[] {
  const raw =
    input instanceof URLSearchParams
      ? input.getAll(key)
      : Array.isArray(input[key])
        ? (input[key] as string[])
        : input[key]
          ? [input[key] as string]
          : [];

  return raw
    .flatMap((entry) => entry.split(","))
    .map((entry) => entry.trim())
    .filter(Boolean);
}

export function parseCatalogueSearchParams(
  input: CatalogueSearchParamInput,
): CatalogueBrowserQueryState {
  const q = getParamFirst(input, "q").trim();
  const rawCategoryId = getParamFirst(input, "category_id").trim();
  const categoryId = isValidUuid(rawCategoryId) ? rawCategoryId : null;
  const dietary = Array.from(new Set(getParamList(input, "dietary")));
  const inStockOnly = getParamFirst(input, "in_stock_only") === "true";
  const sort = normalizeSortOrder(getParamFirst(input, "sort"));
  const offset = parseNonNegativeInt(getParamFirst(input, "offset"), 0);

  return {
    q,
    categoryId,
    dietary,
    inStockOnly,
    sort,
    offset,
  };
}

export function buildCatalogueQueryParams(
  params: CatalogueBrowserQueryState,
  options?: { limit?: number },
): URLSearchParams {
  const search = new URLSearchParams();
  if (params.q) {
    search.set("q", params.q);
  }
  if (params.categoryId) {
    search.set("category_id", params.categoryId);
  }
  for (const tag of params.dietary) {
    search.append("dietary", tag);
  }
  if (params.inStockOnly) {
    search.set("in_stock_only", "true");
  }
  if (params.sort !== "relevance") {
    search.set("sort", params.sort);
  }
  if (params.offset > 0) {
    search.set("offset", String(params.offset));
  }
  if (options?.limit !== undefined) {
    search.set("limit", String(options.limit));
  }
  return search;
}

export function buildCatalogueHref(params: CatalogueBrowserQueryState): string {
  const queryStr = buildCatalogueQueryParams(params).toString();
  return queryStr ? `/catalogue?${queryStr}` : "/catalogue";
}

export function serializeCatalogueQueryState(params: CatalogueBrowserQueryState): string {
  return buildCatalogueQueryParams({
    ...params,
    dietary: [...params.dietary].sort(),
  }).toString();
}
