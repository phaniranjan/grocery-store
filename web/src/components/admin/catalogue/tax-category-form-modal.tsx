"use client";

import { useEffect, useId, useState, type FormEvent } from "react";
import {
  isNonNegativeDecimalString,
  parseBffError,
} from "@/components/admin/catalogue/admin-catalogue-helpers";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { TaxCategoryResponse } from "@/lib/admin-catalogue/types";

export interface TaxCategoryFormModalProps {
  taxCategory: TaxCategoryResponse | null;
  onClose: () => void;
  onSessionExpired: () => void;
  onSaved: (saved: TaxCategoryResponse, mode: "created" | "updated") => void;
}

export function TaxCategoryFormModal({
  taxCategory,
  onClose,
  onSessionExpired,
  onSaved,
}: TaxCategoryFormModalProps) {
  const titleId = useId();
  const isEditing = taxCategory !== null;

  const [code, setCode] = useState(taxCategory?.code ?? "");
  const [name, setName] = useState(taxCategory?.name ?? "");
  const [rate, setRate] = useState(taxCategory?.rate ?? "");
  const [isActive, setIsActive] = useState(taxCategory?.is_active ?? true);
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

    const normalizedCode = code.trim().toUpperCase();
    if (!/^[A-Z0-9_]{1,32}$/.test(normalizedCode)) {
      setErrorMessage("VAT code must be 1–32 uppercase letters, digits, or underscores.");
      return;
    }
    if (!name.trim()) {
      setErrorMessage("Display name is required.");
      return;
    }
    if (!isNonNegativeDecimalString(rate, 4) || Number(rate) > 1) {
      setErrorMessage("Rate decimal must be between 0.0000 and 1.0000 (e.g. 0.2300 for 23%).");
      return;
    }

    setIsSubmitting(true);
    try {
      const endpoint = isEditing
        ? `/api/admin/tax-categories/${taxCategory.id}`
        : "/api/admin/tax-categories";
      const method = isEditing ? "PATCH" : "POST";

      const resp = await fetch(endpoint, {
        method,
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          code: normalizedCode,
          name: name.trim(),
          rate: rate.trim(),
          is_active: isActive,
        }),
      });
      if (resp.status === 401) {
        onSessionExpired();
        return;
      }
      if (!resp.ok) {
        const parsed = await parseBffError(resp, "Unable to save VAT category.");
        setErrorMessage(parsed.message);
        return;
      }
      const saved = (await resp.json()) as TaxCategoryResponse;
      onSaved(saved, isEditing ? "updated" : "created");
    } catch {
      setErrorMessage("Network error while saving VAT category. Please retry.");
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
              {isEditing ? `Edit VAT Category — ${taxCategory.code}` : "Create VAT Category"}
            </h2>
            <p className="mt-1 text-sm text-stone-600">
              System Admin only. Rates are stored as decimals (0.2300 = 23%).
            </p>
          </div>
          <Button type="button" variant="ghost" onClick={onClose} disabled={isSubmitting}>
            Close
          </Button>
        </div>

        <form onSubmit={handleSubmit} className="mt-5 space-y-4">
          <Input
            id="vat-code"
            label="VAT code"
            value={code}
            onChange={(e) => setCode(e.target.value)}
            placeholder="REDUCED_13_5"
            disabled={isSubmitting}
            required
          />
          <Input
            id="vat-name"
            label="Display name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Second Reduced 13.5%"
            disabled={isSubmitting}
            required
          />
          <Input
            id="vat-rate"
            label="Rate decimal (0–1)"
            value={rate}
            onChange={(e) => setRate(e.target.value)}
            placeholder="0.1350"
            disabled={isSubmitting}
            required
          />
          <label className="flex cursor-pointer items-center gap-2 text-sm text-stone-800">
            <input
              type="checkbox"
              checked={isActive}
              onChange={(e) => setIsActive(e.target.checked)}
              disabled={isSubmitting}
              className="h-4 w-4 rounded border-stone-300 text-brand-600 focus:ring-brand-600"
            />
            <span>Active for product assignment</span>
          </label>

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
              {isSubmitting ? "Saving..." : "Save VAT Category"}
            </Button>
          </div>
        </form>
      </div>
    </div>
  );
}
