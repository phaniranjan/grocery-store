"use client";

import { useEffect, useId, useState, type FormEvent } from "react";
import {
  isNonNegativeDecimalString,
  parseBffError,
  parseCsvTags,
  type FlatCategoryOption,
} from "@/components/admin/catalogue/admin-catalogue-helpers";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type {
  PricingUnit,
  ProductResponse,
  TaxCategoryResponse,
} from "@/lib/admin-catalogue/types";

export interface ProductFormModalProps {
  product: ProductResponse | null;
  categories: FlatCategoryOption[];
  taxCategories: TaxCategoryResponse[];
  onClose: () => void;
  onSessionExpired: () => void;
  onSaved: (saved: ProductResponse, mode: "created" | "updated") => void;
}

export function ProductFormModal({
  product,
  categories,
  taxCategories,
  onClose,
  onSessionExpired,
  onSaved,
}: ProductFormModalProps) {
  const titleId = useId();
  const isEditing = product !== null;

  const [name, setName] = useState(product?.name ?? "");
  const [sku, setSku] = useState(product?.sku ?? "");
  const [slug, setSlug] = useState(product?.slug ?? "");
  const [brand, setBrand] = useState(product?.brand ?? "");
  const [barcode, setBarcode] = useState(product?.barcode ?? "");
  const [categoryId, setCategoryId] = useState(
    product?.category_id ?? categories[0]?.category.id ?? "",
  );
  const [taxCategoryId, setTaxCategoryId] = useState(
    product?.tax_category_id ?? taxCategories[0]?.id ?? "",
  );
  const [pricingUnit, setPricingUnit] = useState<PricingUnit>(product?.pricing_unit ?? "UNIT");
  const [unitLabel, setUnitLabel] = useState(product?.unit_display_label ?? "");
  const [weightGrams, setWeightGrams] = useState(
    product?.estimated_weight_grams ? String(product.estimated_weight_grams) : "",
  );
  const [retailPrice, setRetailPrice] = useState(product?.unit_price_incl_vat ?? "");
  const [compareAtPrice, setCompareAtPrice] = useState(product?.compare_at_price ?? "");
  const [depositAmount, setDepositAmount] = useState(product?.deposit_amount_eur ?? "0.00");
  const [initialStock, setInitialStock] = useState("10.000");
  const [lowThreshold, setLowThreshold] = useState("5.000");
  const [dietaryText, setDietaryText] = useState((product?.dietary_tags ?? []).join(", "));
  const [allergensText, setAllergensText] = useState((product?.allergens ?? []).join(", "));
  const [description, setDescription] = useState(product?.description ?? "");
  const [isAgeRestricted, setIsAgeRestricted] = useState(product?.is_age_restricted ?? false);
  const [isActive, setIsActive] = useState(product?.is_active ?? true);

  const [isSubmitting, setIsSubmitting] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape" && !isSubmitting) {
        onClose();
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [isSubmitting, onClose]);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setErrorMessage(null);

    if (!name.trim()) {
      setErrorMessage("Product name is required.");
      return;
    }
    if (!categoryId) {
      setErrorMessage("Please select a category.");
      return;
    }
    if (!unitLabel.trim()) {
      setErrorMessage("Unit display label is required (e.g. 1L, 500g).");
      return;
    }
    let parsedWeight: number | null = null;
    if (pricingUnit === "KG" || weightGrams.trim()) {
      const n = Number.parseInt(weightGrams.trim(), 10);
      if (!Number.isFinite(n) || n <= 0) {
        setErrorMessage("Estimated weight (grams) must be a positive whole number for KG items.");
        return;
      }
      parsedWeight = n;
    }

    setIsSubmitting(true);
    try {
      if (!isEditing) {
        if (!sku.trim()) {
          setErrorMessage("SKU is required.");
          setIsSubmitting(false);
          return;
        }
        if (!taxCategoryId) {
          setErrorMessage("Please select a VAT category.");
          setIsSubmitting(false);
          return;
        }
        if (!isNonNegativeDecimalString(retailPrice, 2)) {
          setErrorMessage("Retail price must be a non-negative EUR amount (up to 2 decimals).");
          setIsSubmitting(false);
          return;
        }
        if (compareAtPrice.trim() && !isNonNegativeDecimalString(compareAtPrice, 2)) {
          setErrorMessage("Compare-at price must be a non-negative EUR amount.");
          setIsSubmitting(false);
          return;
        }
        if (!isNonNegativeDecimalString(depositAmount, 2)) {
          setErrorMessage("DRS deposit must be a non-negative EUR amount.");
          setIsSubmitting(false);
          return;
        }

        const resp = await fetch("/api/admin/catalogue/products", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            category_id: categoryId,
            tax_category_id: taxCategoryId,
            sku: sku.trim(),
            barcode: barcode.trim() || null,
            name: name.trim(),
            slug: slug.trim() || null,
            brand: brand.trim() || null,
            description: description.trim() || null,
            pricing_unit: pricingUnit,
            unit_display_label: unitLabel.trim(),
            estimated_weight_grams: parsedWeight,
            unit_price_incl_vat: retailPrice.trim(),
            compare_at_price: compareAtPrice.trim() || null,
            deposit_amount_eur: depositAmount.trim() || "0.00",
            allergens: parseCsvTags(allergensText),
            dietary_tags: parseCsvTags(dietaryText),
            is_age_restricted: isAgeRestricted,
            is_active: isActive,
            initial_stock_qty: initialStock.trim() || "0.000",
            low_stock_threshold: lowThreshold.trim() || "5.000",
          }),
        });
        if (resp.status === 401) {
          onSessionExpired();
          return;
        }
        if (!resp.ok) {
          const parsed = await parseBffError(resp, "Unable to create product.");
          setErrorMessage(parsed.message);
          return;
        }
        const saved = (await resp.json()) as ProductResponse;
        onSaved(saved, "created");
        return;
      }

      const resp = await fetch(`/api/admin/catalogue/products/${product.id}`, {
        method: "PATCH",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          category_id: categoryId,
          barcode: barcode.trim() || null,
          name: name.trim(),
          slug: slug.trim() || null,
          brand: brand.trim() || null,
          description: description.trim() || null,
          pricing_unit: pricingUnit,
          unit_display_label: unitLabel.trim(),
          estimated_weight_grams: parsedWeight,
          allergens: parseCsvTags(allergensText),
          dietary_tags: parseCsvTags(dietaryText),
          is_age_restricted: isAgeRestricted,
          is_active: isActive,
        }),
      });
      if (resp.status === 401) {
        onSessionExpired();
        return;
      }
      if (!resp.ok) {
        const parsed = await parseBffError(resp, "Unable to update product.");
        setErrorMessage(parsed.message);
        return;
      }
      const saved = (await resp.json()) as ProductResponse;
      onSaved(saved, "updated");
    } catch {
      setErrorMessage("Network error while saving product. Please retry.");
    } finally {
      setIsSubmitting(false);
    }
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      className="fixed inset-0 z-50 flex items-center justify-center bg-stone-900/50 p-4 backdrop-blur-xs"
    >
      <div className="max-h-[90vh] w-full max-w-2xl overflow-y-auto rounded-2xl border border-stone-200 bg-white p-6 shadow-xl">
        <div className="flex items-start justify-between gap-4 border-b border-stone-200 pb-4">
          <div>
            <h2 id={titleId} className="text-xl font-bold text-stone-900">
              {isEditing ? `Edit Product — ${product.name}` : "Create Product"}
            </h2>
            <p className="mt-1 text-sm text-stone-600">
              {isEditing
                ? "Update product metadata, category placement, tags, and storefront visibility."
                : "Create a product record alongside its initial inventory and VAT assignment."}
            </p>
          </div>
          <Button type="button" variant="ghost" onClick={onClose} disabled={isSubmitting}>
            Close
          </Button>
        </div>

        <form onSubmit={handleSubmit} className="mt-5 space-y-4">
          <div className="grid gap-4 sm:grid-cols-2">
            <Input
              id="prod-name"
              label="Product name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Organic Irish Milk 2L"
              disabled={isSubmitting}
              required
            />
            {!isEditing ? (
              <Input
                id="prod-sku"
                label="SKU"
                value={sku}
                onChange={(e) => setSku(e.target.value)}
                placeholder="IE-DAIRY-009"
                disabled={isSubmitting}
                required
              />
            ) : (
              <Input
                id="prod-slug"
                label="Slug"
                value={slug}
                onChange={(e) => setSlug(e.target.value)}
                disabled={isSubmitting}
              />
            )}

            <div>
              <label htmlFor="prod-category" className="block text-sm font-medium text-stone-800">
                Category
              </label>
              <select
                id="prod-category"
                value={categoryId}
                onChange={(e) => setCategoryId(e.target.value)}
                disabled={isSubmitting}
                className="mt-1.5 block min-h-11 w-full rounded-lg border border-stone-300 bg-white px-3.5 py-2 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              >
                {categories.map((opt) => (
                  <option key={opt.category.id} value={opt.category.id}>
                    {opt.displayLabel}
                    {!opt.category.is_active ? " (Hidden)" : ""}
                  </option>
                ))}
              </select>
            </div>

            {!isEditing ? (
              <div>
                <label
                  htmlFor="prod-vat"
                  className="block text-sm font-medium text-stone-800"
                >
                  VAT category
                </label>
                <select
                  id="prod-vat"
                  value={taxCategoryId}
                  onChange={(e) => setTaxCategoryId(e.target.value)}
                  disabled={isSubmitting}
                  className="mt-1.5 block min-h-11 w-full rounded-lg border border-stone-300 bg-white px-3.5 py-2 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
                >
                  {taxCategories.map((tc) => (
                    <option key={tc.id} value={tc.id}>
                      {tc.name} ({tc.code})
                    </option>
                  ))}
                </select>
              </div>
            ) : (
              <Input
                id="prod-brand-edit"
                label="Brand"
                value={brand}
                onChange={(e) => setBrand(e.target.value)}
                disabled={isSubmitting}
              />
            )}

            {!isEditing ? (
              <Input
                id="prod-brand"
                label="Brand"
                value={brand}
                onChange={(e) => setBrand(e.target.value)}
                placeholder="Glenisk"
                disabled={isSubmitting}
              />
            ) : null}

            <Input
              id="prod-barcode"
              label="Barcode"
              value={barcode}
              onChange={(e) => setBarcode(e.target.value)}
              placeholder="539000100009"
              disabled={isSubmitting}
            />

            <div>
              <label htmlFor="prod-unit" className="block text-sm font-medium text-stone-800">
                Pricing unit
              </label>
              <select
                id="prod-unit"
                value={pricingUnit}
                onChange={(e) => setPricingUnit(e.target.value as PricingUnit)}
                disabled={isSubmitting}
                className="mt-1.5 block min-h-11 w-full rounded-lg border border-stone-300 bg-white px-3.5 py-2 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              >
                <option value="UNIT">Fixed unit (UNIT)</option>
                <option value="KG">Weighted per kg (KG)</option>
              </select>
            </div>

            <Input
              id="prod-unit-label"
              label="Unit label"
              value={unitLabel}
              onChange={(e) => setUnitLabel(e.target.value)}
              placeholder="2L or per kg"
              disabled={isSubmitting}
              required
            />

            <Input
              id="prod-weight"
              label="Estimated weight (g)"
              type="number"
              min={1}
              value={weightGrams}
              onChange={(e) => setWeightGrams(e.target.value)}
              placeholder={pricingUnit === "KG" ? "Required for KG items" : "Optional"}
              disabled={isSubmitting}
            />

            {!isEditing ? (
              <>
                <Input
                  id="prod-price"
                  label="Retail price incl. VAT (€)"
                  value={retailPrice}
                  onChange={(e) => setRetailPrice(e.target.value)}
                  placeholder="2.45"
                  disabled={isSubmitting}
                  required
                />
                <Input
                  id="prod-compare-price"
                  label="Compare-at price (€)"
                  value={compareAtPrice}
                  onChange={(e) => setCompareAtPrice(e.target.value)}
                  placeholder="Optional"
                  disabled={isSubmitting}
                />
                <Input
                  id="prod-deposit"
                  label="DRS deposit (€)"
                  value={depositAmount}
                  onChange={(e) => setDepositAmount(e.target.value)}
                  disabled={isSubmitting}
                />
                <Input
                  id="prod-stock"
                  label="Initial stock qty"
                  value={initialStock}
                  onChange={(e) => setInitialStock(e.target.value)}
                  disabled={isSubmitting}
                />
                <Input
                  id="prod-threshold"
                  label="Low stock threshold"
                  value={lowThreshold}
                  onChange={(e) => setLowThreshold(e.target.value)}
                  disabled={isSubmitting}
                />
              </>
            ) : null}

            <Input
              id="prod-dietary"
              label="Dietary tags (comma-separated)"
              value={dietaryText}
              onChange={(e) => setDietaryText(e.target.value)}
              placeholder="organic, vegan"
              disabled={isSubmitting}
            />
            <Input
              id="prod-allergens"
              label="Allergens (comma-separated)"
              value={allergensText}
              onChange={(e) => setAllergensText(e.target.value)}
              placeholder="Milk, Gluten"
              disabled={isSubmitting}
            />
          </div>

          <div>
            <label
              htmlFor="prod-description"
              className="block text-sm font-medium text-stone-800"
            >
              Description
            </label>
            <textarea
              id="prod-description"
              rows={2}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              disabled={isSubmitting}
              className="mt-1.5 block w-full rounded-lg border border-stone-300 bg-white px-3.5 py-2 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
            />
          </div>

          <div className="flex flex-wrap gap-6 pt-1">
            <label className="flex cursor-pointer items-center gap-2 text-sm text-stone-800">
              <input
                type="checkbox"
                checked={isActive}
                onChange={(e) => setIsActive(e.target.checked)}
                disabled={isSubmitting}
                className="h-4 w-4 rounded border-stone-300 text-brand-600 focus:ring-brand-600"
              />
              <span>Visible on storefront</span>
            </label>
            <label className="flex cursor-pointer items-center gap-2 text-sm text-stone-800">
              <input
                type="checkbox"
                checked={isAgeRestricted}
                onChange={(e) => setIsAgeRestricted(e.target.checked)}
                disabled={isSubmitting}
                className="h-4 w-4 rounded border-stone-300 text-brand-600 focus:ring-brand-600"
              />
              <span>Age restricted (18+)</span>
            </label>
          </div>

          {errorMessage ? (
            <div
              role="alert"
              className="rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-sm text-red-800"
            >
              {errorMessage}
            </div>
          ) : null}

          <div className="flex justify-end gap-3 border-t border-stone-200 pt-4">
            <Button type="button" variant="secondary" onClick={onClose} disabled={isSubmitting}>
              Cancel
            </Button>
            <Button type="submit" variant="primary" disabled={isSubmitting}>
              {isSubmitting ? "Saving..." : "Save Product"}
            </Button>
          </div>
        </form>
      </div>
    </div>
  );
}
