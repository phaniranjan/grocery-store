"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { CategorySidebar } from "@/components/storefront/category-sidebar";
import { ProductCard } from "@/components/storefront/product-card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type {
  CategoryTreeNode,
  ProductSortOrder,
  StorefrontProductListResponse,
} from "@/lib/catalogue/types";

const QUICK_DIETARY_FILTERS = ["vegan", "vegetarian", "gluten-free", "organic"] as const;
const PAGE_SIZE = 24;

export interface StorefrontCatalogueBrowserProps {
  initialCategories: CategoryTreeNode[];
  initialProducts: StorefrontProductListResponse;
  initialQuery: {
    q: string;
    categoryId: string | null;
    dietary: string[];
    inStockOnly: boolean;
    sort: ProductSortOrder;
    offset: number;
  };
  initialError?: string | null;
}

function buildQueryParams(params: {
  q: string;
  categoryId: string | null;
  dietary: string[];
  inStockOnly: boolean;
  sort: ProductSortOrder;
  offset: number;
  includeLimit?: boolean;
}): URLSearchParams {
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
  if (params.includeLimit) {
    search.set("limit", String(PAGE_SIZE));
  }
  return search;
}

export function StorefrontCatalogueBrowser({
  initialCategories,
  initialProducts,
  initialQuery,
  initialError = null,
}: StorefrontCatalogueBrowserProps) {
  const router = useRouter();
  const routerRef = useRef(router);
  routerRef.current = router;

  const isFirstMount = useRef(true);
  const abortControllerRef = useRef<AbortController | null>(null);

  const [searchInput, setSearchInput] = useState(initialQuery.q);
  const [appliedSearch, setAppliedSearch] = useState(initialQuery.q);
  const [selectedCategoryId, setSelectedCategoryId] = useState<string | null>(
    initialQuery.categoryId,
  );
  const [selectedDietary, setSelectedDietary] = useState<string[]>(initialQuery.dietary);
  const [inStockOnly, setInStockOnly] = useState(initialQuery.inStockOnly);
  const [sortOrder, setSortOrder] = useState<ProductSortOrder>(initialQuery.sort);
  const [offset, setOffset] = useState(initialQuery.offset);

  const [productsResponse, setProductsResponse] =
    useState<StorefrontProductListResponse>(initialProducts);
  const [isLoading, setIsLoading] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(initialError);

  const categoryNameById = useMemo(() => {
    const map = new Map<string, string>();
    for (const dept of initialCategories) {
      map.set(dept.id, dept.name);
      for (const child of dept.children ?? []) {
        map.set(child.id, `${dept.name} · ${child.name}`);
      }
    }
    return map;
  }, [initialCategories]);

  const loadProducts = useCallback(
    async (
      nextState: {
        q: string;
        categoryId: string | null;
        dietary: string[];
        inStockOnly: boolean;
        sort: ProductSortOrder;
        offset: number;
      },
      syncUrl = true,
    ) => {
      abortControllerRef.current?.abort();
      const controller = new AbortController();
      abortControllerRef.current = controller;

      if (syncUrl) {
        const urlParams = buildQueryParams(nextState);
        const queryStr = urlParams.toString();
        routerRef.current.replace(queryStr ? `/catalogue?${queryStr}` : "/catalogue", {
          scroll: false,
        });
      }

      const apiParams = buildQueryParams({ ...nextState, includeLimit: true });
      setIsLoading(true);
      setErrorMessage(null);

      try {
        const response = await fetch(`/api/catalogue/products?${apiParams.toString()}`, {
          method: "GET",
          signal: controller.signal,
        });

        if (!response.ok) {
          let message = "Unable to load products right now. Please try again.";
          try {
            const payload = (await response.json()) as { error?: { message?: string } };
            if (payload.error?.message) {
              message = payload.error.message;
            }
          } catch {
            // Preserve generic message on non-JSON failure
          }
          setErrorMessage(message);
          return;
        }

        const data = (await response.json()) as StorefrontProductListResponse;
        setProductsResponse(data);
      } catch (error) {
        if (error instanceof DOMException && error.name === "AbortError") {
          return;
        }
        setErrorMessage("Network error while loading the product catalogue. Please retry.");
      } finally {
        if (abortControllerRef.current === controller) {
          setIsLoading(false);
        }
      }
    },
    [],
  );

  useEffect(() => {
    if (isFirstMount.current) {
      isFirstMount.current = false;
      return;
    }
    void loadProducts({
      q: appliedSearch,
      categoryId: selectedCategoryId,
      dietary: selectedDietary,
      inStockOnly,
      sort: sortOrder,
      offset,
    });
  }, [
    appliedSearch,
    inStockOnly,
    loadProducts,
    offset,
    selectedCategoryId,
    selectedDietary,
    sortOrder,
  ]);

  useEffect(() => {
    return () => {
      abortControllerRef.current?.abort();
    };
  }, []);

  function handleSearchSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setOffset(0);
    setAppliedSearch(searchInput.trim());
  }

  function handleCategorySelect(categoryId: string | null) {
    setOffset(0);
    setSelectedCategoryId(categoryId);
  }

  function handleToggleDietary(tag: string) {
    setOffset(0);
    setSelectedDietary((prev) =>
      prev.includes(tag) ? prev.filter((item) => item !== tag) : [...prev, tag],
    );
  }

  function handleResetFilters() {
    setSearchInput("");
    setAppliedSearch("");
    setSelectedCategoryId(null);
    setSelectedDietary([]);
    setInStockOnly(false);
    setSortOrder("relevance");
    setOffset(0);
  }

  const hasActiveFilters =
    Boolean(appliedSearch) ||
    selectedCategoryId !== null ||
    selectedDietary.length > 0 ||
    inStockOnly ||
    sortOrder !== "relevance";

  const selectedCategoryLabel = selectedCategoryId
    ? categoryNameById.get(selectedCategoryId) ?? "Selected category"
    : "All Departments";

  const items = productsResponse.items;
  const total = productsResponse.total;
  const hasPrev = offset > 0;
  const hasNext = offset + items.length < total;
  const startIndex = total === 0 ? 0 : offset + 1;
  const endIndex = offset + items.length;

  return (
    <div className="mx-auto max-w-6xl space-y-6 px-4 py-8 sm:px-6 sm:py-10">
      <div className="flex flex-wrap items-end justify-between gap-4 border-b border-stone-200 pb-6">
        <div>
          <Badge tone="brand">Live Storefront Catalogue</Badge>
          <h1 className="mt-2.5 text-3xl font-bold tracking-tight text-stone-900">
            Browse Groceries
          </h1>
          <p className="mt-1 text-sm text-stone-600">
            Search Irish groceries, filter by department or dietary preference, and review
            transparent VAT &amp; Re-turn DRS pricing.
          </p>
        </div>
        <p className="text-sm font-medium text-stone-700" aria-live="polite">
          {isLoading ? "Updating catalogue..." : `${total} products in ${selectedCategoryLabel}`}
        </p>
      </div>

      <div className="grid gap-8 lg:grid-cols-[240px_1fr]">
        <aside>
          <Card className="p-4">
            <CategorySidebar
              categories={initialCategories}
              selectedCategoryId={selectedCategoryId}
              onSelectCategory={handleCategorySelect}
              disabled={isLoading}
            />
          </Card>
        </aside>

        <div className="space-y-5">
          <Card className="p-4">
            <form onSubmit={handleSearchSubmit} className="space-y-3">
              <div className="flex flex-wrap items-center gap-3">
                <div className="min-w-[220px] flex-1">
                  <label htmlFor="catalogue-search" className="sr-only">
                    Search products, brands, or descriptions
                  </label>
                  <input
                    id="catalogue-search"
                    type="search"
                    placeholder="Search apples, milk, Kerrygold..."
                    value={searchInput}
                    onChange={(event) => setSearchInput(event.target.value)}
                    className="block min-h-11 w-full rounded-lg border border-stone-300 bg-white px-3.5 py-2 text-sm text-stone-900 placeholder:text-stone-400 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
                  />
                </div>

                <div>
                  <label htmlFor="catalogue-sort" className="sr-only">
                    Sort products
                  </label>
                  <select
                    id="catalogue-sort"
                    value={sortOrder}
                    onChange={(event) => {
                      setOffset(0);
                      setSortOrder(event.target.value as ProductSortOrder);
                    }}
                    className="min-h-11 rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
                  >
                    <option value="relevance">Sort: Relevance</option>
                    <option value="name_asc">Sort: Name (A–Z)</option>
                    <option value="price_asc">Sort: Price (Low to High)</option>
                    <option value="price_desc">Sort: Price (High to Low)</option>
                    <option value="newest">Sort: Newest</option>
                  </select>
                </div>

                <Button type="submit" variant="primary" disabled={isLoading}>
                  Search
                </Button>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-xs font-semibold text-stone-600">Dietary:</span>
                  {QUICK_DIETARY_FILTERS.map((tag) => {
                    const active = selectedDietary.includes(tag);
                    return (
                      <button
                        key={tag}
                        type="button"
                        aria-pressed={active}
                        onClick={() => handleToggleDietary(tag)}
                        className={
                          active
                            ? "rounded-full border border-brand-600 bg-brand-600 px-3 py-1 text-xs font-semibold text-white"
                            : "rounded-full border border-stone-300 bg-white px-3 py-1 text-xs font-medium text-stone-700 hover:bg-stone-100"
                        }
                      >
                        {tag}
                      </button>
                    );
                  })}
                </div>

                <div className="flex flex-wrap items-center gap-3">
                  <label className="flex cursor-pointer items-center gap-2 text-xs font-medium text-stone-800">
                    <input
                      type="checkbox"
                      checked={inStockOnly}
                      onChange={(event) => {
                        setOffset(0);
                        setInStockOnly(event.target.checked);
                      }}
                      className="h-4 w-4 rounded border-stone-300 text-brand-600 focus:ring-brand-600"
                    />
                    <span>In stock only</span>
                  </label>

                  {hasActiveFilters ? (
                    <Button type="button" variant="ghost" onClick={handleResetFilters}>
                      Clear filters
                    </Button>
                  ) : null}
                </div>
              </div>
            </form>
          </Card>

          {errorMessage ? (
            <div
              role="alert"
              className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800"
            >
              <span>{errorMessage}</span>
              <Button
                type="button"
                variant="secondary"
                onClick={() =>
                  void loadProducts(
                    {
                      q: appliedSearch,
                      categoryId: selectedCategoryId,
                      dietary: selectedDietary,
                      inStockOnly,
                      sort: sortOrder,
                      offset,
                    },
                    false,
                  )
                }
              >
                Retry
              </Button>
            </div>
          ) : null}

          {items.length === 0 ? (
            <Card className="p-8 text-center">
              <h2 className="text-lg font-bold text-stone-900">No products found</h2>
              <p className="mt-1.5 text-sm text-stone-600">
                {errorMessage
                  ? "We could not retrieve products from the backend right now."
                  : "Try adjusting your search terms, category selection, or dietary filters."}
              </p>
              {hasActiveFilters ? (
                <div className="mt-4">
                  <Button type="button" variant="secondary" onClick={handleResetFilters}>
                    Reset all filters
                  </Button>
                </div>
              ) : null}
            </Card>
          ) : (
            <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
              {items.map((product) => (
                <ProductCard
                  key={product.id}
                  product={product}
                  categoryName={categoryNameById.get(product.category_id)}
                />
              ))}
            </div>
          )}

          {total > 0 ? (
            <div className="flex flex-wrap items-center justify-between gap-3 border-t border-stone-200 pt-4 text-xs text-stone-600">
              <p>
                Showing {startIndex}–{endIndex} of {total} products
              </p>
              <div className="flex gap-2">
                <Button
                  type="button"
                  variant="secondary"
                  disabled={!hasPrev || isLoading}
                  onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
                >
                  Previous
                </Button>
                <Button
                  type="button"
                  variant="secondary"
                  disabled={!hasNext || isLoading}
                  onClick={() => setOffset(offset + PAGE_SIZE)}
                >
                  Next
                </Button>
              </div>
            </div>
          ) : null}
        </div>
      </div>
    </div>
  );
}
