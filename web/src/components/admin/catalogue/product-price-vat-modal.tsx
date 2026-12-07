"use client";

import { useEffect, useId, useState, type FormEvent } from "react";
import {
  formatVatPercent,
  isNonNegativeDecimalString,
  parseBffError,
} from "@/components/admin/catalogue/admin-catalogue-helpers";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { ProductResponse, TaxCategoryResponse } from "@/lib/admin-catalogue/types";

export interface ProductPriceVatModalProps {
  product: ProductResponse;
  taxCategories: TaxCategoryResponse[];
  onClose: () => void;
  onSessionExpired: () => void;
  onSaved: (updated: ProductResponse) => void;
}

export function ProductPriceVatModal({
  product,
  taxCategories,
  onClose,
  onSessionExpired,
  onSaved,
}: ProductPriceVatModalProps) {
  const titleId = useId();
  const [retailPrice, setRetailPrice] = useState(product.unit_price_incl_vat);
  const [compareAtPrice, setCompareAtPrice] = useState(product.compare_at_price ?? "");
  const [depositAmount, setDepositAmount] = useState(product.deposit_amount_eur);
  const [taxCategoryId, setTaxCategoryId] = useState(product.tax_category_id);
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

    if (!isNonNegativeDecimalString(retailPrice, 2)) {
      setErrorMessage("Retail price must be a non-negative EUR amount (e.g. 2.95).");
      return;
    }
    if (compareAtPrice.trim() && !isNonNegativeDecimalString(compareAtPrice, 2)) {
      setErrorMessage("Compare-at price must be a non-negative EUR amount.");
      return;
    }
    if (!isNonNegativeDecimalString(depositAmount, 2)) {
      setErrorMessage("DRS deposit must be a non-negative EUR amount.");
      return;
    }

    setIsSubmitting(true);
    try {
      const resp = await fetch(`/api/admin/catalogue/products/${product.id}/price`, {
        method: "PUT",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          unit_price_incl_vat: retailPrice.trim(),
          compare_at_price: compareAtPrice.trim() || null,
          deposit_amount_eur: depositAmount.trim() || "0.00",
          tax_category_id: taxCategoryId,
        }),
      });
      if (resp.status === 401) {
        onSessionExpired();
        return;
      }
      if (!resp.ok) {
        const parsed = await parseBffError(resp, "Unable to update pricing and VAT.");
        setErrorMessage(parsed.message);
        return;
      }
      const updated = (await resp.json()) as ProductResponse;
      onSaved(updated);
    } catch {
      setErrorMessage("Network error while updating pricing. Please retry.");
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
      <div className="w-full max-w-lg rounded-2xl border border-stone-200 bg-white p-6 shadow-xl">
        <div className="flex items-start justify-between gap-4 border-b border-stone-200 pb-4">
          <div>
            <h2 id={titleId} className="text-xl font-bold text-stone-900">
              Update Price &amp; VAT
            </h2>
            <p className="mt-1 text-sm text-stone-600">
              {product.name} ({product.sku})
            </p>
          </div>
          <Button type="button" variant="ghost" onClick={onClose} disabled={isSubmitting}>
            Close
          </Button>
        </div>

        <form onSubmit={handleSubmit} className="mt-5 space-y-4">
          <Input
            id="price-retail"
            label="Retail price incl. VAT (€)"
            value={retailPrice}
            onChange={(e) => setRetailPrice(e.target.value)}
            disabled={isSubmitting}
            required
          />
          <Input
            id="price-compare"
            label="Compare-at price (€)"
            value={compareAtPrice}
            onChange={(e) => setCompareAtPrice(e.target.value)}
            placeholder="Leave blank to clear"
            disabled={isSubmitting}
          />
          <Input
            id="price-deposit"
            label="DRS deposit (€, 0% VAT)"
            value={depositAmount}
            onChange={(e) => setDepositAmount(e.target.value)}
            disabled={isSubmitting}
            required
          />

          <div>
            <label htmlFor="price-vat" className="block text-sm font-medium text-stone-800">
              VAT category
            </label>
            <select
              id="price-vat"
              value={taxCategoryId}
              onChange={(e) => setTaxCategoryId(e.target.value)}
              disabled={isSubmitting}
              className="mt-1.5 block min-h-11 w-full rounded-lg border border-stone-300 bg-white px-3.5 py-2 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
            >
              {taxCategories.map((tc) => (
                <option key={tc.id} value={tc.id}>
                  {tc.name} ({formatVatPercent(tc.rate)}) — {tc.code}
                </option>
              ))}
            </select>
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
              {isSubmitting ? "Saving..." : "Save Pricing"}
            </Button>
          </div>
        </form>
      </div>
    </div>
  );
}
