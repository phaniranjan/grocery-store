import { createApiClient, unwrapApiResult } from "@/lib/api/client";
import { ApiClientError } from "@/lib/api/errors";
import { getServerApiBaseUrl } from "@/lib/env";
import type {
  CategoryTreeNode,
  ProductSortOrder,
  StorefrontProduct,
  StorefrontProductListResponse,
  StorefrontProductQuery,
} from "@/lib/catalogue/types";

export interface CatalogueApiDeps {
  apiBaseUrl?: string;
  fetch?: typeof globalThis.fetch;
}

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const VALID_SORT_ORDERS: ReadonlySet<string> = new Set([
  "relevance",
  "name_asc",
  "price_asc",
  "price_desc",
  "newest",
]);

export const DEFAULT_CATALOGUE_PAGE_SIZE = 24;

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

function buildPublicClient(deps: CatalogueApiDeps = {}) {
  return createApiClient({
    baseUrl: deps.apiBaseUrl ?? getServerApiBaseUrl(),
    fetch: deps.fetch,
  });
}

export async function fetchCategoryTree(
  deps: CatalogueApiDeps = {},
): Promise<CategoryTreeNode[]> {
  const client = buildPublicClient(deps);
  return unwrapApiResult(client.GET("/api/v1/categories"));
}

export async function fetchPublicProducts(
  query: StorefrontProductQuery = {},
  deps: CatalogueApiDeps = {},
): Promise<StorefrontProductListResponse> {
  const client = buildPublicClient(deps);
  const cleanedDietary = (query.dietary ?? [])
    .map((tag) => tag.trim())
    .filter(Boolean);
  const limit = Math.min(100, Math.max(1, query.limit ?? DEFAULT_CATALOGUE_PAGE_SIZE));
  const offset = Math.max(0, query.offset ?? 0);

  return unwrapApiResult(
    client.GET("/api/v1/products", {
      params: {
        query: {
          q: query.q?.trim() || null,
          category_id: isValidUuid(query.categoryId) ? query.categoryId.trim() : null,
          dietary: cleanedDietary.length > 0 ? cleanedDietary : null,
          in_stock_only: Boolean(query.inStockOnly),
          sort: normalizeSortOrder(query.sort),
          limit,
          offset,
        },
      },
    }),
  );
}

export async function fetchPublicProduct(
  productId: string,
  deps: CatalogueApiDeps = {},
): Promise<StorefrontProduct> {
  const client = buildPublicClient(deps);
  return unwrapApiResult(
    client.GET("/api/v1/products/{product_id}", {
      params: { path: { product_id: productId } },
    }),
  );
}

function jsonCatalogueError(status: number, code: string, message: string): Response {
  return Response.json(
    {
      error: {
        code,
        message,
      },
    },
    { status, headers: { "Cache-Control": "no-store" } },
  );
}

function mapPublicApiError(error: ApiClientError, fallbackMessage: string): Response {
  const status = error.status === 0 ? 503 : error.status;
  return jsonCatalogueError(
    status,
    error.code,
    error.status === 0 ? fallbackMessage : error.message,
  );
}

export async function handlePublicCategoriesGet(
  deps: CatalogueApiDeps = {},
): Promise<Response> {
  try {
    const categories = await fetchCategoryTree(deps);
    return Response.json(categories, {
      status: 200,
      headers: { "Cache-Control": "no-store" },
    });
  } catch (error) {
    if (error instanceof ApiClientError) {
      return mapPublicApiError(error, "Category directory is temporarily unavailable.");
    }
    return jsonCatalogueError(
      503,
      "CATALOGUE_SERVICE_UNAVAILABLE",
      "Category directory is temporarily unavailable.",
    );
  }
}

export async function handlePublicProductsGet(
  request: Request,
  deps: CatalogueApiDeps = {},
): Promise<Response> {
  const url = new URL(request.url);
  const rawCategoryId = url.searchParams.get("category_id")?.trim();
  if (rawCategoryId && !isValidUuid(rawCategoryId)) {
    return jsonCatalogueError(400, "INVALID_CATEGORY_ID", "Invalid category identifier.");
  }

  const rawSort = url.searchParams.get("sort");
  if (rawSort && !VALID_SORT_ORDERS.has(rawSort)) {
    return jsonCatalogueError(422, "INVALID_SORT_ORDER", "Unsupported product sort order.");
  }

  const query: StorefrontProductQuery = {
    q: url.searchParams.get("q")?.trim() || undefined,
    categoryId: rawCategoryId || undefined,
    dietary: url.searchParams
      .getAll("dietary")
      .flatMap((entry) => entry.split(","))
      .map((entry) => entry.trim())
      .filter(Boolean),
    inStockOnly: url.searchParams.get("in_stock_only") === "true",
    sort: normalizeSortOrder(rawSort),
    limit: Math.min(
      100,
      Math.max(1, parseNonNegativeInt(url.searchParams.get("limit"), DEFAULT_CATALOGUE_PAGE_SIZE)),
    ),
    offset: parseNonNegativeInt(url.searchParams.get("offset"), 0),
  };

  try {
    const data = await fetchPublicProducts(query, deps);
    return Response.json(data, {
      status: 200,
      headers: { "Cache-Control": "no-store" },
    });
  } catch (error) {
    if (error instanceof ApiClientError) {
      return mapPublicApiError(error, "Product catalogue is temporarily unavailable.");
    }
    return jsonCatalogueError(
      503,
      "CATALOGUE_SERVICE_UNAVAILABLE",
      "Product catalogue is temporarily unavailable.",
    );
  }
}

export async function handlePublicProductDetailGet(
  productId: string,
  deps: CatalogueApiDeps = {},
): Promise<Response> {
  if (!isValidUuid(productId)) {
    return jsonCatalogueError(400, "INVALID_PRODUCT_ID", "Invalid product identifier.");
  }

  try {
    const data = await fetchPublicProduct(productId, deps);
    return Response.json(data, {
      status: 200,
      headers: { "Cache-Control": "no-store" },
    });
  } catch (error) {
    if (error instanceof ApiClientError) {
      return mapPublicApiError(error, "Product details are temporarily unavailable.");
    }
    return jsonCatalogueError(
      503,
      "CATALOGUE_SERVICE_UNAVAILABLE",
      "Product details are temporarily unavailable.",
    );
  }
}
