"use client";

import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { CategorySidebar } from "@/components/storefront/category-sidebar";
import { ProductCard } from "@/components/storefront/product-card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import {
  DEFAULT_CATALOGUE_PAGE_SIZE,
  buildCatalogueHref,
  buildCatalogueQueryParams,
  parseCatalogueSearchParams,
  serializeCatalogueQueryState,
  type CatalogueBrowserQueryState,
} from "@/lib/catalogue/query";
import type {
  CategoryTreeNode,
  ProductSortOrder,
  StorefrontProductListResponse,
} from "@/lib/catalogue/types";

const QUICK_DIETARY_FILTERS = ["vegan", "vegetarian", "gluten-free", "organic"] as const;

export interface StorefrontCatalogueBrowserProps {
  initialCategories: CategoryTreeNode[];
  initialProducts: StorefrontProductListResponse;
  initialQuery: CatalogueBrowserQueryState;
  initialError?: string | null;
}

export function StorefrontCatalogueBrowser({
  initialCategories,
  initialProducts,
  initialQuery,
  initialError = null,
}: StorefrontCatalogueBrowserProps) {
  const abortControllerRef = useRef<AbortController | null>(null);

  const [searchInput, setSearchInput] = useState(initialQuery.q);
  const [appliedQuery, setAppliedQuery] = useState<CatalogueBrowserQueryState>(initialQuery);
  const appliedQueryRef = useRef(appliedQuery);
  appliedQueryRef.current = appliedQuery;

  const [productsResponse, setProductsResponse] =
    useState<StorefrontProductListResponse>(initialProducts);
  const [isLoading, setIsLoading] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(initialError);

  const serializedInitialQuery = serializeCatalogueQueryState(initialQuery);
  const lastSyncedInitialQueryRef = useRef(serializedInitialQuery);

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

  const loadProducts = useCallback(async (nextState: CatalogueBrowserQueryState) => {
    abortControllerRef.current?.abort();
    const controller = new AbortController();
    abortControllerRef.current = controller;

    const apiParams = buildCatalogueQueryParams(nextState, {
      limit: DEFAULT_CATALOGUE_PAGE_SIZE,
    });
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
  }, []);

  const applyFilterTransition = useCallback(
    (nextState: CatalogueBrowserQueryState, historyMode: "push" | "none" = "push") => {
      setSearchInput(nextState.q);
      setAppliedQuery(nextState);
      appliedQueryRef.current = nextState;

      if (historyMode === "push" && typeof window !== "undefined") {
        const nextUrl = buildCatalogueHref(nextState);
        const currentUrl = `${window.location.pathname}${window.location.search}`;
        if (nextUrl !== currentUrl) {
          window.history.pushState(null, "", nextUrl);
        }
      }

      void loadProducts(nextState);
    },
    [loadProducts],
  );

  useEffect(() => {
    const handlePopState = () => {
      if (window.location.pathname !== "/catalogue") {
        return;
      }
      const nextState = parseCatalogueSearchParams(new URLSearchParams(window.location.search));
      if (
        serializeCatalogueQueryState(nextState) ===
        serializeCatalogueQueryState(appliedQueryRef.current)
      ) {
        return;
      }
      applyFilterTransition(nextState, "none");
    };

    window.addEventListener("popstate", handlePopState);
    return () => {
      window.removeEventListener("popstate", handlePopState);
    };
  }, [applyFilterTransition]);

  useEffect(() => {
    if (serializedInitialQuery === lastSyncedInitialQueryRef.current) {
      return;
    }
    lastSyncedInitialQueryRef.current = serializedInitialQuery;
    abortControllerRef.current?.abort();
    setSearchInput(initialQuery.q);
    setAppliedQuery(initialQuery);
    appliedQueryRef.current = initialQuery;
    setProductsResponse(initialProducts);
    setErrorMessage(initialError);
    setIsLoading(false);
  }, [initialError, initialProducts, initialQuery, serializedInitialQuery]);

  useEffect(() => {
    return () => {
      abortControllerRef.current?.abort();
    };
  }, []);

  function handleSearchSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    applyFilterTransition({
      ...appliedQuery,
      q: searchInput.trim(),
      offset: 0,
    });
  }

  function handleCategorySelect(categoryId: string | null) {
    applyFilterTransition({
      ...appliedQuery,
      categoryId,
      offset: 0,
    });
  }

  function handleToggleDietary(tag: string) {
    const nextDietary = appliedQuery.dietary.includes(tag)
      ? appliedQuery.dietary.filter((item) => item !== tag)
      : [...appliedQuery.dietary, tag];
    applyFilterTransition({
      ...appliedQuery,
      dietary: nextDietary,
      offset: 0,
    });
  }

  function handleSortChange(nextSort: ProductSortOrder) {
    applyFilterTransition({
      ...appliedQuery,
      sort: nextSort,
      offset: 0,
    });
  }

  function handleInStockChange(nextInStockOnly: boolean) {
    applyFilterTransition({
      ...appliedQuery,
      inStockOnly: nextInStockOnly,
      offset: 0,
    });
  }

  function handlePageChange(nextOffset: number) {
    applyFilterTransition({
      ...appliedQuery,
      offset: Math.max(0, nextOffset),
    });
  }

  function handleResetFilters() {
    applyFilterTransition({
      q: "",
      categoryId: null,
      dietary: [],
      inStockOnly: false,
      sort: "relevance",
      offset: 0,
    });
  }

  const hasActiveFilters =
    Boolean(appliedQuery.q) ||
    appliedQuery.categoryId !== null ||
    appliedQuery.dietary.length > 0 ||
    appliedQuery.inStockOnly ||
    appliedQuery.sort !== "relevance";

  const selectedCategoryLabel = appliedQuery.categoryId
    ? categoryNameById.get(appliedQuery.categoryId) ?? "Selected category"
    : "All Departments";

  const items = productsResponse.items;
  const total = productsResponse.total;
  const hasPrev = appliedQuery.offset > 0;
  const hasNext = appliedQuery.offset + items.length < total;
  const startIndex = total === 0 ? 0 : appliedQuery.offset + 1;
  const endIndex = appliedQuery.offset + items.length;

  return (
    <div className="mx-auto max-w-7xl space-y-6 px-4 py-8 sm:px-6 sm:py-10 lg:px-8">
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

      <div className="grid gap-6 lg:grid-cols-[256px_minmax(0,1fr)] lg:gap-8">
        <aside className="min-w-0 lg:sticky lg:top-24 lg:self-start">
          <Card className="p-3 sm:p-4">
            <CategorySidebar
              categories={initialCategories}
              selectedCategoryId={appliedQuery.categoryId}
              onSelectCategory={handleCategorySelect}
              disabled={isLoading}
            />
          </Card>
        </aside>

        <div className="min-w-0 space-y-5">
          <Card className="p-4">
            <form onSubmit={handleSearchSubmit} className="space-y-3">
              <div className="grid gap-3 sm:grid-cols-[minmax(0,1fr)_auto_auto] sm:items-center">
                <div className="min-w-0">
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

                <div className="min-w-0">
                  <label htmlFor="catalogue-sort" className="sr-only">
                    Sort products
                  </label>
                  <select
                    id="catalogue-sort"
                    value={appliedQuery.sort}
                    onChange={(event) =>
                      handleSortChange(event.target.value as ProductSortOrder)
                    }
                    className="min-h-11 w-full rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 sm:w-auto"
                  >
                    <option value="relevance">Sort: Relevance</option>
                    <option value="name_asc">Sort: Name (A–Z)</option>
                    <option value="price_asc">Sort: Price (Low to High)</option>
                    <option value="price_desc">Sort: Price (High to Low)</option>
                    <option value="newest">Sort: Newest</option>
                  </select>
                </div>

                <Button
                  type="submit"
                  variant="primary"
                  disabled={isLoading}
                  className="w-full sm:w-auto"
                >
                  Search
                </Button>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-xs font-semibold text-stone-600">Dietary:</span>
                  {QUICK_DIETARY_FILTERS.map((tag) => {
                    const active = appliedQuery.dietary.includes(tag);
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
                      checked={appliedQuery.inStockOnly}
                      onChange={(event) => handleInStockChange(event.target.checked)}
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
                onClick={() => void loadProducts(appliedQuery)}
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
            <div className="grid grid-cols-1 gap-5 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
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
                  onClick={() => handlePageChange(appliedQuery.offset - DEFAULT_CATALOGUE_PAGE_SIZE)}
                >
                  Previous
                </Button>
                <Button
                  type="button"
                  variant="secondary"
                  disabled={!hasNext || isLoading}
                  onClick={() => handlePageChange(appliedQuery.offset + DEFAULT_CATALOGUE_PAGE_SIZE)}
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
