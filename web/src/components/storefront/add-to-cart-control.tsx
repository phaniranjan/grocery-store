"use client";

import Link from "next/link";
import { useState } from "react";
import { useOptionalStorefrontCart } from "@/components/storefront/cart-provider";
import { Button } from "@/components/ui/button";
import {
  formatMilliQty,
  parseMilliQty,
  readGuestCartEntries,
  validateCartQuantityInput,
  writeGuestCartEntries,
} from "@/lib/cart/guest-cart";
import type { SubstitutionPreference } from "@/lib/cart/types";
import type { StorefrontProduct } from "@/lib/catalogue/types";

export interface AddToCartControlProps {
  product: StorefrontProduct;
  variant: "card" | "detail";
}

export function AddToCartControl({ product, variant }: AddToCartControlProps) {
  const cartCtx = useOptionalStorefrontCart();
  const isKg = product.pricing_unit === "KG";
  const defaultQty = isKg ? "1.000" : "1";

  const [quantityInput, setQuantityInput] = useState(defaultQty);
  const [substitutionPref, setSubstitutionPref] =
    useState<SubstitutionPreference>("ALLOW_SIMILAR");
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [feedback, setFeedback] = useState<{ type: "success" | "error"; message: string } | null>(
    null,
  );

  const existingInCart = cartCtx?.cart?.items.find((item) => item.product_id === product.id);
  const canAdd = product.is_active && product.in_stock;

  function stepQuantity(direction: 1 | -1) {
    const stepMilli = isKg ? 250n : 1000n;
    const currentMilli = parseMilliQty(quantityInput) ?? (isKg ? 1000n : 1000n);
    const nextMilli = currentMilli + BigInt(direction) * stepMilli;
    if (nextMilli <= 0n) {
      return;
    }
    setQuantityInput(isKg ? formatMilliQty(nextMilli) : String(nextMilli / 1000n));
    setFeedback(null);
  }

  async function handleAdd(targetQty: string) {
    setFeedback(null);
    setIsSubmitting(true);

    try {
      if (cartCtx) {
        const result = await cartCtx.addItem(
          product,
          targetQty,
          variant === "detail" ? substitutionPref : undefined,
        );
        if (!result.ok) {
          setFeedback({ type: "error", message: result.error ?? "Unable to add item to cart." });
          return;
        }
        setFeedback({ type: "success", message: `Added ${product.name} to cart.` });
        return;
      }

      // Fallback when rendered outside StorefrontCartProvider (e.g. isolated component renders)
      const validated = validateCartQuantityInput(targetQty, product.pricing_unit);
      if (!validated.ok) {
        setFeedback({ type: "error", message: validated.message });
        return;
      }
      const entries = readGuestCartEntries();
      const idx = entries.findIndex((entry) => entry.product_id === product.id);
      const existingEntry = idx >= 0 ? entries[idx] : undefined;
      const currentMilli = existingEntry ? (parseMilliQty(existingEntry.quantity) ?? 0n) : 0n;
      const availableMilli = parseMilliQty(product.available_qty) ?? 0n;
      const nextMilli = currentMilli + validated.milli;
      if (nextMilli > availableMilli) {
        setFeedback({
          type: "error",
          message: `Only ${product.available_qty} of ${product.name} available in stock.`,
        });
        return;
      }
      const nextEntry = {
        product_id: product.id,
        quantity: formatMilliQty(nextMilli),
        substitution_pref: variant === "detail" ? substitutionPref : ("ALLOW_SIMILAR" as const),
        unit_price_snapshot_eur: product.unit_price_incl_vat,
        deposit_snapshot_eur: product.deposit_amount_eur,
        tax_rate_snapshot: product.tax_category.rate,
      };
      if (idx >= 0) {
        entries[idx] = nextEntry;
      } else {
        entries.push(nextEntry);
      }
      writeGuestCartEntries(entries);
      setFeedback({ type: "success", message: `Added ${product.name} to cart.` });
    } finally {
      setIsSubmitting(false);
    }
  }

  if (variant === "card") {
    return (
      <div className="space-y-1.5">
        <Button
          type="button"
          variant={canAdd ? "primary" : "secondary"}
          disabled={!canAdd || isSubmitting || Boolean(cartCtx?.isMutating)}
          onClick={() => void handleAdd(defaultQty)}
          className="min-h-10 w-full text-xs"
        >
          {!product.is_active
            ? "Unavailable"
            : !product.in_stock
              ? "Out of Stock"
              : existingInCart
                ? `Add Another (${existingInCart.quantity} in cart)`
                : isKg
                  ? "Add 1 kg to Cart"
                  : "Add to Cart"}
        </Button>

        {feedback ? (
          <p
            role={feedback.type === "error" ? "alert" : "status"}
            className={
              feedback.type === "error"
                ? "text-xs font-medium text-red-700"
                : "text-xs font-medium text-brand-700"
            }
          >
            {feedback.message}{" "}
            {feedback.type === "success" ? (
              <Link href="/cart" className="underline">
                View Cart
              </Link>
            ) : null}
          </p>
        ) : null}
      </div>
    );
  }

  return (
    <div className="space-y-3 rounded-xl border border-stone-200 bg-white p-4">
      <div className="grid gap-3 sm:grid-cols-2">
        <div>
          <label
            htmlFor={`detail-qty-${product.id}`}
            className="block text-xs font-semibold text-stone-700"
          >
            Quantity ({isKg ? "kg, up to 3 decimals" : "whole units"})
          </label>
          <div className="mt-1.5 flex items-center gap-1.5">
            <button
              type="button"
              aria-label="Decrease quantity"
              disabled={!canAdd || isSubmitting}
              onClick={() => stepQuantity(-1)}
              className="inline-flex h-10 w-10 items-center justify-center rounded-lg border border-stone-300 bg-stone-50 text-sm font-bold text-stone-800 hover:bg-stone-100 disabled:opacity-50"
            >
              -
            </button>
            <input
              id={`detail-qty-${product.id}`}
              type="text"
              inputMode="decimal"
              value={quantityInput}
              disabled={!canAdd || isSubmitting}
              onChange={(event) => {
                setQuantityInput(event.target.value);
                setFeedback(null);
              }}
              className="h-10 w-full rounded-lg border border-stone-300 bg-white px-3 text-center text-sm font-semibold text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
            />
            <button
              type="button"
              aria-label="Increase quantity"
              disabled={!canAdd || isSubmitting}
              onClick={() => stepQuantity(1)}
              className="inline-flex h-10 w-10 items-center justify-center rounded-lg border border-stone-300 bg-stone-50 text-sm font-bold text-stone-800 hover:bg-stone-100 disabled:opacity-50"
            >
              +
            </button>
          </div>
        </div>

        <div>
          <label
            htmlFor={`detail-sub-${product.id}`}
            className="block text-xs font-semibold text-stone-700"
          >
            If unavailable during picking
          </label>
          <select
            id={`detail-sub-${product.id}`}
            value={substitutionPref}
            disabled={!canAdd || isSubmitting}
            onChange={(event) => setSubstitutionPref(event.target.value as SubstitutionPreference)}
            className="mt-1.5 h-10 w-full rounded-lg border border-stone-300 bg-white px-3 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
          >
            <option value="ALLOW_SIMILAR">Allow similar replacement</option>
            <option value="REFUND">Refund item instead</option>
          </select>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-3">
        <Button
          type="button"
          variant="primary"
          disabled={!canAdd || isSubmitting || Boolean(cartCtx?.isMutating)}
          onClick={() => void handleAdd(quantityInput)}
          className="min-h-11 flex-1"
        >
          {!product.is_active
            ? "Currently Unavailable"
            : !product.in_stock
              ? "Out of Stock"
              : isSubmitting
                ? "Adding..."
                : "Add to Cart"}
        </Button>
        <Link
          href="/cart"
          className="inline-flex min-h-11 items-center justify-center rounded-lg border border-stone-300 bg-white px-4 py-2 text-sm font-semibold text-stone-900 hover:bg-stone-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
        >
          View Cart{cartCtx && cartCtx.itemCount > 0 ? ` (${cartCtx.itemCount})` : ""}
        </Link>
      </div>

      {existingInCart ? (
        <p className="text-xs text-stone-600">
          Currently in your cart: <span className="font-semibold">{existingInCart.quantity}</span>
        </p>
      ) : null}

      {feedback ? (
        <p
          role={feedback.type === "error" ? "alert" : "status"}
          className={
            feedback.type === "error"
              ? "rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs font-medium text-red-800"
              : "rounded-lg border border-brand-600/20 bg-brand-50 px-3 py-2 text-xs font-medium text-brand-900"
          }
        >
          {feedback.message}
        </p>
      ) : null}
    </div>
  );
}
