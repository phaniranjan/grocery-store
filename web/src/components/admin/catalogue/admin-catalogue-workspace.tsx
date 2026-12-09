"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { AdminPortalHeader } from "@/components/admin/admin-session-gate";
import {
  flattenCategoryOptions,
  formatEur,
  formatVatPercent,
  parseBffError,
} from "@/components/admin/catalogue/admin-catalogue-helpers";
import { CategoryFormModal } from "@/components/admin/catalogue/category-form-modal";
import { CatalogueEnrichmentPanel } from "@/components/admin/catalogue/catalogue-enrichment-panel";
import { ProductFormModal } from "@/components/admin/catalogue/product-form-modal";
import { ProductImageModal } from "@/components/admin/catalogue/product-image-modal";
import { ProductPriceVatModal } from "@/components/admin/catalogue/product-price-vat-modal";
import { TaxCategoryFormModal } from "@/components/admin/catalogue/tax-category-form-modal";
import { ProductImageFrame } from "@/components/storefront/product-image-frame";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type {
  CategoryResponse,
  CategoryTreeNode,
  ProductListResponse,
  ProductResponse,
  TaxCategoryResponse,
} from "@/lib/admin-catalogue/types";
import { isSystemAdminRole, type AuthenticatedUser } from "@/lib/auth/roles";

type ActiveTab = "products" | "categories" | "vat" | "enrichment";
type VisibilityFilter = "all" | "active" | "hidden";
const PAGE_SIZE = 20;

export interface AdminCatalogueWorkspaceProps {
  user: AuthenticatedUser;
}

export function AdminCatalogueWorkspace({ user }: AdminCatalogueWorkspaceProps) {
  const router = useRouter();
  const routerRef = useRef(router);
  routerRef.current = router;

  const isSystemAdmin = isSystemAdminRole(user.role);

  const [activeTab, setActiveTab] = useState<ActiveTab>("products");
  const [categoriesTree, setCategoriesTree] = useState<CategoryTreeNode[]>([]);
  const [taxCategories, setTaxCategories] = useState<TaxCategoryResponse[]>([]);
  const [products, setProducts] = useState<ProductResponse[]>([]);
  const [totalProducts, setTotalProducts] = useState(0);

  const [searchInput, setSearchInput] = useState("");
  const [appliedSearch, setAppliedSearch] = useState("");
  const [categoryFilter, setCategoryFilter] = useState("");
  const [visibilityFilter, setVisibilityFilter] = useState<VisibilityFilter>("all");
  const [offset, setOffset] = useState(0);

  const [isLoading, setIsLoading] = useState(true);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [statusNotice, setStatusNotice] = useState<string | null>(null);
  const [togglingProductId, setTogglingProductId] = useState<string | null>(null);

  const [isCreateProductOpen, setIsCreateProductOpen] = useState(false);
  const [editingProduct, setEditingProduct] = useState<ProductResponse | null>(null);
  const [pricingProduct, setPricingProduct] = useState<ProductResponse | null>(null);
  const [imageProduct, setImageProduct] = useState<ProductResponse | null>(null);

  const [isCategoryModalOpen, setIsCategoryModalOpen] = useState(false);
  const [editingCategory, setEditingCategory] = useState<CategoryResponse | null>(null);

  const [isTaxModalOpen, setIsTaxModalOpen] = useState(false);
  const [editingTaxCategory, setEditingTaxCategory] = useState<TaxCategoryResponse | null>(null);

  const handleSessionExpired = useCallback(() => {
    routerRef.current.replace("/admin/login?reason=session_expired&next=%2Fadmin%2Fcatalogue");
  }, []);

  const loadMetadata = useCallback(async () => {
    try {
      const [catResp, taxResp] = await Promise.all([
        fetch("/api/admin/catalogue/categories", {
          method: "GET",
          credentials: "same-origin",
        }),
        fetch("/api/admin/tax-categories", {
          method: "GET",
          credentials: "same-origin",
        }),
      ]);
      if (catResp.status === 401 || taxResp.status === 401) {
        handleSessionExpired();
        return;
      }
      if (catResp.ok) {
        setCategoriesTree((await catResp.json()) as CategoryTreeNode[]);
      }
      if (taxResp.ok) {
        setTaxCategories((await taxResp.json()) as TaxCategoryResponse[]);
      }
    } catch {
      // Metadata load errors surface cleanly on products load or explicit actions
    }
  }, [handleSessionExpired]);

  const loadProducts = useCallback(async () => {
    setIsLoading(true);
    setErrorMessage(null);
    try {
      const params = new URLSearchParams({
        limit: String(PAGE_SIZE),
        offset: String(offset),
        sort: "name_asc",
      });
      if (appliedSearch) {
        params.set("q", appliedSearch);
      }
      if (categoryFilter) {
        params.set("category_id", categoryFilter);
      }
      if (visibilityFilter === "active") {
        params.set("is_active", "true");
      } else if (visibilityFilter === "hidden") {
        params.set("is_active", "false");
      }

      const resp = await fetch(`/api/admin/catalogue/products?${params.toString()}`, {
        method: "GET",
        credentials: "same-origin",
      });
      if (resp.status === 401) {
        handleSessionExpired();
        return;
      }
      if (!resp.ok) {
        const parsed = await parseBffError(resp, "Unable to load catalogue products.");
        setErrorMessage(parsed.message);
        return;
      }
      const data = (await resp.json()) as ProductListResponse;
      setProducts(data.items);
      setTotalProducts(data.total);
    } catch {
      setErrorMessage("Network error while loading catalogue products. Please retry.");
    } finally {
      setIsLoading(false);
    }
  }, [appliedSearch, categoryFilter, handleSessionExpired, offset, visibilityFilter]);

  useEffect(() => {
    void loadMetadata();
  }, [loadMetadata]);

  useEffect(() => {
    void loadProducts();
  }, [loadProducts]);

  const flatCategories = useMemo(
    () => flattenCategoryOptions(categoriesTree),
    [categoriesTree],
  );
  const categoryNameById = useMemo(() => {
    const map = new Map<string, string>();
    for (const opt of flatCategories) {
      map.set(opt.category.id, opt.displayLabel);
    }
    return map;
  }, [flatCategories]);

  function handleSearchSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setOffset(0);
    setAppliedSearch(searchInput.trim());
  }

  function replaceProductInList(updated: ProductResponse) {
    setProducts((prev) => prev.map((item) => (item.id === updated.id ? updated : item)));
  }

  async function handleToggleVisibility(product: ProductResponse) {
    setTogglingProductId(product.id);
    setErrorMessage(null);
    try {
      const resp = await fetch(`/api/admin/catalogue/products/${product.id}`, {
        method: "PATCH",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ is_active: !product.is_active }),
      });
      if (resp.status === 401) {
        handleSessionExpired();
        return;
      }
      if (!resp.ok) {
        const parsed = await parseBffError(resp, "Unable to change product visibility.");
        setErrorMessage(parsed.message);
        return;
      }
      const updated = (await resp.json()) as ProductResponse;
      replaceProductInList(updated);
      setStatusNotice(
        updated.is_active
          ? `${updated.name} is now visible on storefront.`
          : `${updated.name} is now hidden from storefront.`,
      );
    } catch {
      setErrorMessage("Network error while toggling visibility. Please retry.");
    } finally {
      setTogglingProductId(null);
    }
  }

  async function handleDeleteCategory(category: CategoryResponse) {
    setErrorMessage(null);
    try {
      const resp = await fetch(`/api/admin/catalogue/categories/${category.id}`, {
        method: "DELETE",
        credentials: "same-origin",
      });
      if (resp.status === 401) {
        handleSessionExpired();
        return;
      }
      if (!resp.ok) {
        const parsed = await parseBffError(resp, "Unable to delete category.");
        setErrorMessage(parsed.message);
        return;
      }
      setStatusNotice(`Deleted category ${category.name}.`);
      await loadMetadata();
    } catch {
      setErrorMessage("Network error while deleting category. Please retry.");
    }
  }

  const hasPrev = offset > 0;
  const hasNext = offset + products.length < totalProducts;

  return (
    <div className="space-y-6">
      <Card className="p-6 sm:p-8">
        <AdminPortalHeader
          user={user}
          showLogout={false}
          title="Catalogue Management"
          subtitle="Create products, manage category hierarchy, edit pricing & DRS deposits, assign VAT categories, toggle storefront visibility, and upload product imagery."
        />

        <div
          role="tablist"
          aria-label="Catalogue sections"
          className="mt-5 flex flex-wrap gap-2 border-b border-stone-200 pb-4"
        >
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "products"}
            onClick={() => setActiveTab("products")}
            className={`min-h-10 rounded-lg px-4 py-2 text-sm font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 ${
              activeTab === "products"
                ? "bg-brand-600 text-white shadow-sm"
                : "border border-stone-300 bg-white text-stone-800 hover:bg-stone-50"
            }`}
          >
            Products ({totalProducts})
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "categories"}
            onClick={() => setActiveTab("categories")}
            className={`min-h-10 rounded-lg px-4 py-2 text-sm font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 ${
              activeTab === "categories"
                ? "bg-brand-600 text-white shadow-sm"
                : "border border-stone-300 bg-white text-stone-800 hover:bg-stone-50"
            }`}
          >
            Categories ({flatCategories.length})
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "vat"}
            onClick={() => setActiveTab("vat")}
            className={`min-h-10 rounded-lg px-4 py-2 text-sm font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 ${
              activeTab === "vat"
                ? "bg-brand-600 text-white shadow-sm"
                : "border border-stone-300 bg-white text-stone-800 hover:bg-stone-50"
            }`}
          >
            VAT Categories ({taxCategories.length})
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "enrichment"}
            onClick={() => setActiveTab("enrichment")}
            className={`min-h-10 rounded-lg px-4 py-2 text-sm font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 ${
              activeTab === "enrichment"
                ? "border-b-2 border-brand-900 bg-brand-600 text-white shadow-sm"
                : "border border-stone-300 bg-white text-stone-800 hover:bg-stone-50"
            }`}
          >
            Enrichment Review
          </button>
        </div>

        {statusNotice ? (
          <div
            role="status"
            aria-live="polite"
            className="mt-4 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-brand-600/25 bg-brand-50 px-4 py-2.5 text-sm text-brand-900"
          >
            <span>{statusNotice}</span>
            <button
              type="button"
              onClick={() => setStatusNotice(null)}
              className="text-xs font-semibold underline hover:no-underline"
            >
              Dismiss
            </button>
          </div>
        ) : null}

        {errorMessage ? (
          <div
            role="alert"
            className="mt-4 rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800"
          >
            {errorMessage}
          </div>
        ) : null}

        {activeTab === "products" ? (
          <div className="mt-5 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <form
                onSubmit={handleSearchSubmit}
                className="flex flex-1 flex-wrap items-center gap-2.5"
              >
                <div className="min-w-[200px] flex-1">
                  <label htmlFor="catalogue-search" className="sr-only">
                    Search products
                  </label>
                  <input
                    id="catalogue-search"
                    type="search"
                    value={searchInput}
                    onChange={(e) => setSearchInput(e.target.value)}
                    placeholder="Search products by name or brand..."
                    className="block min-h-10 w-full rounded-lg border border-stone-300 bg-white px-3.5 py-2 text-sm text-stone-900 placeholder:text-stone-400 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
                  />
                </div>
                <select
                  aria-label="Filter by category"
                  value={categoryFilter}
                  onChange={(e) => {
                    setCategoryFilter(e.target.value);
                    setOffset(0);
                  }}
                  className="min-h-10 rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
                >
                  <option value="">All categories</option>
                  {flatCategories.map((opt) => (
                    <option key={opt.category.id} value={opt.category.id}>
                      {opt.displayLabel}
                    </option>
                  ))}
                </select>
                <select
                  aria-label="Filter by visibility"
                  value={visibilityFilter}
                  onChange={(e) => {
                    setVisibilityFilter(e.target.value as VisibilityFilter);
                    setOffset(0);
                  }}
                  className="min-h-10 rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
                >
                  <option value="all">All visibility</option>
                  <option value="active">Active only</option>
                  <option value="hidden">Hidden only</option>
                </select>
                <Button type="submit" variant="secondary">
                  Search
                </Button>
              </form>

              <Button
                type="button"
                variant="primary"
                onClick={() => setIsCreateProductOpen(true)}
                disabled={flatCategories.length === 0 || taxCategories.length === 0}
              >
                New Product
              </Button>
            </div>

            <div className="overflow-x-auto rounded-xl border border-stone-200 bg-white">
              <table className="w-full border-collapse text-left text-sm">
                <thead className="bg-stone-50 text-xs font-semibold uppercase tracking-wide text-stone-600">
                  <tr>
                    <th scope="col" className="px-4 py-3">
                      Product
                    </th>
                    <th scope="col" className="px-4 py-3">
                      Category &amp; VAT
                    </th>
                    <th scope="col" className="px-4 py-3 text-right">
                      Price &amp; DRS
                    </th>
                    <th scope="col" className="px-4 py-3">
                      Visibility
                    </th>
                    <th scope="col" className="px-4 py-3 text-right">
                      Actions
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-stone-200">
                  {isLoading ? (
                    <tr>
                      <td colSpan={5} className="px-4 py-8 text-center text-stone-500">
                        Loading catalogue products...
                      </td>
                    </tr>
                  ) : products.length === 0 ? (
                    <tr>
                      <td colSpan={5} className="px-4 py-8 text-center text-stone-500">
                        No catalogue products match the current filters.
                      </td>
                    </tr>
                  ) : (
                    products.map((product) => (
                      <tr key={product.id} className="hover:bg-stone-50/70">
                        <td className="px-4 py-3">
                          <div className="flex items-center gap-3">
                            <div className="w-14 shrink-0">
                              <ProductImageFrame
                                product={{ name: product.name, image_url: product.image_url }}
                                size="cart"
                              />
                            </div>
                            <div className="min-w-0">
                              <div className="font-semibold text-stone-900">{product.name}</div>
                              <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-xs text-stone-500">
                                <span className="font-mono">{product.sku}</span>
                                <span>·</span>
                                <span>{product.unit_display_label}</span>
                                {product.brand ? (
                                  <>
                                    <span>·</span>
                                    <span>{product.brand}</span>
                                  </>
                                ) : null}
                              </div>
                            </div>
                          </div>
                        </td>
                        <td className="px-4 py-3 text-xs text-stone-700">
                          <div className="font-medium text-stone-900">
                            {categoryNameById.get(product.category_id) ?? "Category"}
                          </div>
                          <div className="mt-1">
                            <Badge tone="neutral">
                              {product.tax_category.code} ({formatVatPercent(product.tax_category.rate)})
                            </Badge>
                          </div>
                        </td>
                        <td className="whitespace-nowrap px-4 py-3 text-right">
                          <div className="font-mono font-semibold text-stone-900">
                            {formatEur(product.unit_price_incl_vat)}
                          </div>
                          {product.compare_at_price ? (
                            <div className="font-mono text-xs text-stone-400 line-through">
                              {formatEur(product.compare_at_price)}
                            </div>
                          ) : null}
                          {Number(product.deposit_amount_eur) > 0 ? (
                            <div className="text-xs text-brand-700">
                              +{formatEur(product.deposit_amount_eur)} DRS
                            </div>
                          ) : null}
                        </td>
                        <td className="whitespace-nowrap px-4 py-3">
                          {product.is_active ? (
                            <Badge tone="brand">Active</Badge>
                          ) : (
                            <Badge tone="amber">Hidden</Badge>
                          )}
                        </td>
                        <td className="whitespace-nowrap px-4 py-3 text-right">
                          <div className="inline-flex flex-wrap items-center justify-end gap-1.5">
                            <Button
                              type="button"
                              variant="secondary"
                              onClick={() => setEditingProduct(product)}
                            >
                              Edit
                            </Button>
                            <Button
                              type="button"
                              variant="secondary"
                              onClick={() => setPricingProduct(product)}
                            >
                              Price &amp; VAT
                            </Button>
                            <Button
                              type="button"
                              variant="secondary"
                              onClick={() => setImageProduct(product)}
                            >
                              Image
                            </Button>
                            <Button
                              type="button"
                              variant="ghost"
                              disabled={togglingProductId === product.id}
                              onClick={() => void handleToggleVisibility(product)}
                            >
                              {product.is_active ? "Hide" : "Show"}
                            </Button>
                          </div>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-3 text-xs text-stone-600">
              <span>
                Showing {totalProducts === 0 ? 0 : offset + 1}–{offset + products.length} of{" "}
                {totalProducts} products
              </span>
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
          </div>
        ) : null}

        {activeTab === "categories" ? (
          <div className="mt-5 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <p className="text-sm text-stone-600">
                Manage 2-level store departments, sort order, and visibility. Deleting is permitted
                only when a category has no child categories or products.
              </p>
              <Button
                type="button"
                variant="primary"
                onClick={() => {
                  setEditingCategory(null);
                  setIsCategoryModalOpen(true);
                }}
              >
                New Category
              </Button>
            </div>

            <div className="overflow-x-auto rounded-xl border border-stone-200 bg-white">
              <table className="w-full border-collapse text-left text-sm">
                <thead className="bg-stone-50 text-xs font-semibold uppercase tracking-wide text-stone-600">
                  <tr>
                    <th scope="col" className="px-4 py-3">
                      Category
                    </th>
                    <th scope="col" className="px-4 py-3">
                      Slug
                    </th>
                    <th scope="col" className="px-4 py-3 text-right">
                      Sort Order
                    </th>
                    <th scope="col" className="px-4 py-3">
                      Visibility
                    </th>
                    <th scope="col" className="px-4 py-3 text-right">
                      Actions
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-stone-200">
                  {flatCategories.length === 0 ? (
                    <tr>
                      <td colSpan={5} className="px-4 py-8 text-center text-stone-500">
                        No categories configured yet.
                      </td>
                    </tr>
                  ) : (
                    flatCategories.map((opt) => (
                      <tr key={opt.category.id} className="hover:bg-stone-50/70">
                        <td className="px-4 py-3 font-semibold text-stone-900">
                          {opt.displayLabel}
                        </td>
                        <td className="px-4 py-3 font-mono text-xs text-stone-600">
                          {opt.category.slug}
                        </td>
                        <td className="px-4 py-3 text-right font-mono text-stone-700">
                          {opt.category.sort_order}
                        </td>
                        <td className="px-4 py-3">
                          {opt.category.is_active ? (
                            <Badge tone="brand">Active</Badge>
                          ) : (
                            <Badge tone="amber">Hidden</Badge>
                          )}
                        </td>
                        <td className="whitespace-nowrap px-4 py-3 text-right">
                          <div className="inline-flex items-center gap-2">
                            <Button
                              type="button"
                              variant="secondary"
                              onClick={() => {
                                setEditingCategory(opt.category);
                                setIsCategoryModalOpen(true);
                              }}
                            >
                              Edit
                            </Button>
                            <Button
                              type="button"
                              variant="ghost"
                              onClick={() => void handleDeleteCategory(opt.category)}
                            >
                              Delete
                            </Button>
                          </div>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </div>
        ) : null}

        {activeTab === "vat" ? (
          <div className="mt-5 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <p className="text-sm text-stone-600">
                {isSystemAdmin
                  ? "Configure Irish VAT categories available for product assignment."
                  : "Store Managers can view VAT categories and assign them to products; only System Admin can create or edit VAT rate definitions."}
              </p>
              {isSystemAdmin ? (
                <Button
                  type="button"
                  variant="primary"
                  onClick={() => {
                    setEditingTaxCategory(null);
                    setIsTaxModalOpen(true);
                  }}
                >
                  New VAT Category
                </Button>
              ) : null}
            </div>

            <div className="overflow-x-auto rounded-xl border border-stone-200 bg-white">
              <table className="w-full border-collapse text-left text-sm">
                <thead className="bg-stone-50 text-xs font-semibold uppercase tracking-wide text-stone-600">
                  <tr>
                    <th scope="col" className="px-4 py-3">
                      Code
                    </th>
                    <th scope="col" className="px-4 py-3">
                      Name
                    </th>
                    <th scope="col" className="px-4 py-3 text-right">
                      Rate
                    </th>
                    <th scope="col" className="px-4 py-3">
                      Status
                    </th>
                    {isSystemAdmin ? (
                      <th scope="col" className="px-4 py-3 text-right">
                        Actions
                      </th>
                    ) : null}
                  </tr>
                </thead>
                <tbody className="divide-y divide-stone-200">
                  {taxCategories.map((tc) => (
                    <tr key={tc.id} className="hover:bg-stone-50/70">
                      <td className="px-4 py-3 font-mono text-xs font-semibold text-stone-900">
                        {tc.code}
                      </td>
                      <td className="px-4 py-3 font-medium text-stone-900">{tc.name}</td>
                      <td className="px-4 py-3 text-right font-mono text-stone-800">
                        {formatVatPercent(tc.rate)} ({tc.rate})
                      </td>
                      <td className="px-4 py-3">
                        {tc.is_active ? (
                          <Badge tone="brand">Active</Badge>
                        ) : (
                          <Badge tone="amber">Inactive</Badge>
                        )}
                      </td>
                      {isSystemAdmin ? (
                        <td className="whitespace-nowrap px-4 py-3 text-right">
                          <Button
                            type="button"
                            variant="secondary"
                            onClick={() => {
                              setEditingTaxCategory(tc);
                              setIsTaxModalOpen(true);
                            }}
                          >
                            Edit
                          </Button>
                        </td>
                      ) : null}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        ) : null}

        {activeTab === "enrichment" ? (
          <CatalogueEnrichmentPanel
            products={products}
            onSessionExpired={handleSessionExpired}
            onCatalogUpdated={() => void loadProducts()}
            onStatusNotice={(msg) => setStatusNotice(msg)}
          />
        ) : null}
      </Card>

      {isCreateProductOpen || editingProduct ? (
        <ProductFormModal
          product={editingProduct}
          categories={flatCategories}
          taxCategories={taxCategories}
          onClose={() => {
            setIsCreateProductOpen(false);
            setEditingProduct(null);
          }}
          onSessionExpired={handleSessionExpired}
          onSaved={(saved, mode) => {
            setIsCreateProductOpen(false);
            setEditingProduct(null);
            if (mode === "created") {
              setProducts((prev) => [saved, ...prev]);
              setTotalProducts((prev) => prev + 1);
              setStatusNotice(`Created product ${saved.name} (${saved.sku}).`);
            } else {
              replaceProductInList(saved);
              setStatusNotice(`Updated product ${saved.name}.`);
            }
          }}
        />
      ) : null}

      {pricingProduct ? (
        <ProductPriceVatModal
          product={pricingProduct}
          taxCategories={taxCategories}
          onClose={() => setPricingProduct(null)}
          onSessionExpired={handleSessionExpired}
          onSaved={(updated) => {
            setPricingProduct(null);
            replaceProductInList(updated);
            setStatusNotice(
              `Updated price (${formatEur(updated.unit_price_incl_vat)}) and VAT (${updated.tax_category.code}) for ${updated.name}.`,
            );
          }}
        />
      ) : null}

      {imageProduct ? (
        <ProductImageModal
          product={imageProduct}
          onClose={() => setImageProduct(null)}
          onSessionExpired={handleSessionExpired}
          onUpdated={(updated, notice) => {
            replaceProductInList(updated);
            setImageProduct(updated);
            setStatusNotice(notice);
          }}
        />
      ) : null}

      {isCategoryModalOpen ? (
        <CategoryFormModal
          category={editingCategory}
          rootCategories={categoriesTree}
          onClose={() => {
            setIsCategoryModalOpen(false);
            setEditingCategory(null);
          }}
          onSessionExpired={handleSessionExpired}
          onSaved={(notice) => {
            setIsCategoryModalOpen(false);
            setEditingCategory(null);
            setStatusNotice(notice);
            void loadMetadata();
          }}
        />
      ) : null}

      {isTaxModalOpen && isSystemAdmin ? (
        <TaxCategoryFormModal
          taxCategory={editingTaxCategory}
          onClose={() => {
            setIsTaxModalOpen(false);
            setEditingTaxCategory(null);
          }}
          onSessionExpired={handleSessionExpired}
          onSaved={(saved, mode) => {
            setIsTaxModalOpen(false);
            setEditingTaxCategory(null);
            setTaxCategories((prev) =>
              mode === "created"
                ? [...prev, saved]
                : prev.map((item) => (item.id === saved.id ? saved : item)),
            );
            setStatusNotice(
              mode === "created"
                ? `Created VAT category ${saved.code}.`
                : `Updated VAT category ${saved.code}.`,
            );
          }}
        />
      ) : null}
    </div>
  );
}
