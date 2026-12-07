"use client";

import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";
import { useOptionalStorefrontCart } from "@/components/storefront/cart-provider";
import {
  ProductAvailabilityBadge,
  ProductImageFrame,
  formatEur,
  formatVatPercent,
  hasPositiveDecimal,
} from "@/components/storefront/catalogue-helpers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { formatMilliQty, parseMilliQty } from "@/lib/cart/guest-cart";
import type { CartItemResponse, SubstitutionPreference } from "@/lib/cart/types";
import type { ActivePromotionSummaryResponse } from "@/lib/promotions/types";

function CartItemRow({
  item,
  isMutating,
  onUpdateItem,
  onRemoveItem,
}: {
  item: CartItemResponse;
  isMutating: boolean;
  onUpdateItem: (
    productId: string,
    updates: { quantity?: string; substitution_pref?: SubstitutionPreference },
    pricingUnit: CartItemResponse["pricing_unit"],
  ) => Promise<{ ok: boolean; error?: string }>;
  onRemoveItem: (productId: string) => Promise<{ ok: boolean; error?: string }>;
}) {
  const isKg = item.pricing_unit === "KG";
  const formattedInitialQty = isKg
    ? item.quantity
    : String((parseMilliQty(item.quantity) ?? 1000n) / 1000n);

  const [qtyInput, setQtyInput] = useState(formattedInitialQty);
  const [itemError, setItemError] = useState<string | null>(null);

  useEffect(() => {
    setQtyInput(formattedInitialQty);
  }, [formattedInitialQty]);

  const showDrs = hasPositiveDecimal(item.deposit_amount_eur);
  const hasPriceAlert = item.price_changed || item.deposit_changed || item.tax_rate_changed;

  async function submitQuantity(nextRaw: string) {
    setItemError(null);
    const result = await onUpdateItem(item.product_id, { quantity: nextRaw }, item.pricing_unit);
    if (!result.ok) {
      setItemError(result.error ?? "Unable to update quantity.");
    }
  }

  async function stepQuantity(direction: 1 | -1) {
    const stepMilli = isKg ? 250n : 1000n;
    const currentMilli = parseMilliQty(qtyInput) ?? 1000n;
    const nextMilli = currentMilli + BigInt(direction) * stepMilli;
    if (nextMilli <= 0n) {
      return;
    }
    const nextStr = isKg ? formatMilliQty(nextMilli) : String(nextMilli / 1000n);
    setQtyInput(nextStr);
    await submitQuantity(nextStr);
  }

  async function handleSubstitutionChange(pref: SubstitutionPreference) {
    setItemError(null);
    const result = await onUpdateItem(
      item.product_id,
      { substitution_pref: pref },
      item.pricing_unit,
    );
    if (!result.ok) {
      setItemError(result.error ?? "Unable to update substitution preference.");
    }
  }

  return (
    <Card className="p-4 sm:p-5">
      <div className="flex flex-col gap-4 sm:flex-row">
        <div className="w-full shrink-0 sm:w-28">
          <Link
            href={`/products/${item.product_id}`}
            aria-hidden="true"
            tabIndex={-1}
            className="block rounded-xl"
          >
            <ProductImageFrame
              product={{ name: item.name, image_url: item.image_url }}
              size="cart"
            />
          </Link>
        </div>

        <div className="min-w-0 flex-1 space-y-3">
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div>
              <h2 className="text-base font-bold text-stone-900">
                <Link
                  href={`/products/${item.product_id}`}
                  className="hover:text-brand-700 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
                >
                  {item.name}
                </Link>
              </h2>
              <p className="mt-0.5 text-xs text-stone-600">
                {item.brand ? `${item.brand} · ` : ""}
                {item.unit_display_label}
                {isKg ? " (per kg)" : ""} · SKU {item.sku}
              </p>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <ProductAvailabilityBadge inStock={item.in_stock} lowStock={item.low_stock} />
              <Badge tone="neutral">
                {item.tax_category.name} ({formatVatPercent(item.tax_category.rate)} VAT)
              </Badge>
            </div>
          </div>

          <div className="flex flex-wrap items-baseline gap-3 text-sm">
            <span className="font-bold text-stone-900">
              {formatEur(item.unit_price_incl_vat)}
            </span>
            <span className="text-xs text-stone-500">
              {isKg ? "per kg" : "each"} (snapshot {formatEur(item.unit_price_snapshot_eur)})
            </span>
            {showDrs ? (
              <span className="text-xs font-medium text-amber-900">
                + {formatEur(item.deposit_amount_eur)} DRS deposit (0% VAT)
              </span>
            ) : null}
          </div>

          {item.warnings.length > 0 ? (
            <div
              role="status"
              className="space-y-1.5 rounded-xl border border-amber-200 bg-amber-50/90 px-3.5 py-2.5 text-xs text-amber-950"
            >
              {item.warnings.map((warning) => (
                <p key={`${warning.code}-${warning.message}`} className="font-medium">
                  {warning.message}
                </p>
              ))}
              {hasPriceAlert ? (
                <div className="pt-1">
                  <Button
                    type="button"
                    variant="secondary"
                    disabled={isMutating}
                    onClick={() => void submitQuantity(item.quantity)}
                    className="min-h-8 px-3 py-1 text-xs"
                  >
                    Accept updated price ({formatEur(item.unit_price_incl_vat)})
                  </Button>
                </div>
              ) : null}
            </div>
          ) : null}

          <div className="flex flex-wrap items-end justify-between gap-4 border-t border-stone-100 pt-3">
            <div className="flex flex-wrap items-end gap-3">
              <div>
                <label
                  htmlFor={`cart-qty-${item.product_id}`}
                  className="block text-xs font-semibold text-stone-700"
                >
                  Quantity
                </label>
                <div className="mt-1 flex items-center gap-1.5">
                  <button
                    type="button"
                    aria-label={`Decrease quantity of ${item.name}`}
                    disabled={isMutating}
                    onClick={() => void stepQuantity(-1)}
                    className="inline-flex h-9 w-9 items-center justify-center rounded-lg border border-stone-300 bg-white text-sm font-bold text-stone-800 hover:bg-stone-50 disabled:opacity-50"
                  >
                    -
                  </button>
                  <input
                    id={`cart-qty-${item.product_id}`}
                    aria-label={`Quantity for ${item.name}`}
                    type="text"
                    inputMode="decimal"
                    value={qtyInput}
                    disabled={isMutating}
                    onChange={(event) => {
                      setQtyInput(event.target.value);
                      setItemError(null);
                    }}
                    className="h-9 w-20 rounded-lg border border-stone-300 bg-white px-2 text-center text-sm font-semibold text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
                  />
                  <button
                    type="button"
                    aria-label={`Increase quantity of ${item.name}`}
                    disabled={isMutating}
                    onClick={() => void stepQuantity(1)}
                    className="inline-flex h-9 w-9 items-center justify-center rounded-lg border border-stone-300 bg-white text-sm font-bold text-stone-800 hover:bg-stone-50 disabled:opacity-50"
                  >
                    +
                  </button>
                  <Button
                    type="button"
                    variant="secondary"
                    disabled={isMutating}
                    onClick={() => void submitQuantity(qtyInput)}
                    className="min-h-9 px-3 py-1 text-xs"
                  >
                    Update
                  </Button>
                </div>
              </div>

              <div>
                <label
                  htmlFor={`cart-sub-${item.product_id}`}
                  className="block text-xs font-semibold text-stone-700"
                >
                  Substitution
                </label>
                <select
                  id={`cart-sub-${item.product_id}`}
                  value={item.substitution_pref}
                  disabled={isMutating}
                  onChange={(event) =>
                    void handleSubstitutionChange(event.target.value as SubstitutionPreference)
                  }
                  className="mt-1 h-9 rounded-lg border border-stone-300 bg-white px-2.5 text-xs font-medium text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
                >
                  <option value="ALLOW_SIMILAR">Allow similar replacement</option>
                  <option value="REFUND">Refund if unavailable</option>
                </select>
              </div>
            </div>

            <div className="flex items-center gap-4">
              <div className="text-right">
                <p className="text-xs text-stone-500">Line total</p>
                <p className="text-base font-bold text-stone-900">
                  {formatEur(item.line_total_incl_vat)}
                </p>
                {hasPositiveDecimal(item.line_deposit_total) ? (
                  <p className="text-[11px] text-amber-900">
                    Incl. {formatEur(item.line_deposit_total)} DRS
                  </p>
                ) : null}
              </div>

              <Button
                type="button"
                variant="ghost"
                disabled={isMutating}
                onClick={() => void onRemoveItem(item.product_id)}
                className="min-h-9 px-2.5 py-1 text-xs text-red-700 hover:bg-red-50 hover:text-red-900"
              >
                Remove
              </Button>
            </div>
          </div>

          {itemError ? (
            <p
              role="alert"
              className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs font-medium text-red-800"
            >
              {itemError}
            </p>
          ) : null}
        </div>
      </div>
    </Card>
  );
}

export function CartWorkspace() {
  const cartCtx = useOptionalStorefrontCart();
  const [actionError, setActionError] = useState<string | null>(null);
  const [promoCodeInput, setPromoCodeInput] = useState("");
  const [promoFeedbackError, setPromoFeedbackError] = useState<string | null>(null);
  const [activePromos, setActivePromos] = useState<ActivePromotionSummaryResponse[]>([]);

  const authStatusForPromos = cartCtx?.authStatus;
  useEffect(() => {
    let cancelled = false;
    async function loadActiveOffers() {
      try {
        const resp = await fetch("/api/promotions/active", { credentials: "same-origin" });
        if (!resp || !resp.ok) {
          return;
        }
        const data = (await resp.json()) as { items?: ActivePromotionSummaryResponse[] };
        if (!cancelled && Array.isArray(data?.items)) {
          setActivePromos(data.items);
        }
      } catch {
        // Best-effort offer discovery should not block cart rendering
      }
    }
    void loadActiveOffers();
    return () => {
      cancelled = true;
    };
  }, [authStatusForPromos]);

  if (!cartCtx || (cartCtx.isLoading && !cartCtx.cart)) {
    return (
      <div className="mx-auto max-w-5xl px-4 py-10 sm:px-6">
        <Card className="p-8 text-center">
          <p className="text-sm font-medium text-stone-600">Loading your shopping cart...</p>
        </Card>
      </div>
    );
  }

  const {
    authStatus,
    customer,
    cart,
    isMutating,
    mergeNotices,
    pendingMergeError,
    pendingGuestCount,
    errorMessage,
    refreshCart,
    updateItem,
    removeItem,
    applyPromo,
    removePromo,
    clearCart,
    logoutCustomer,
    retryGuestMerge,
    dismissPendingMergeError,
    dismissMergeNotices,
  } = cartCtx;

  const isAuthenticated = authStatus === "authenticated" && customer?.user;
  const hasCheckoutBlockers = Boolean(
    cart?.has_warnings || pendingGuestCount > 0 || pendingMergeError,
  );

  async function handlePromoSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setPromoFeedbackError(null);
    const result = await applyPromo(promoCodeInput);
    if (!result.ok) {
      setPromoFeedbackError(result.error ?? "Unable to apply promo code.");
      return;
    }
    setPromoCodeInput("");
  }

  async function handleApplyOfferCode(code: string) {
    setPromoFeedbackError(null);
    const result = await applyPromo(code);
    if (!result.ok) {
      setPromoFeedbackError(result.error ?? "Unable to apply promo code.");
    }
  }

  async function handlePromoRemove() {
    setPromoFeedbackError(null);
    const result = await removePromo();
    if (!result.ok) {
      setPromoFeedbackError(result.error ?? "Unable to remove promo code.");
    }
  }

  return (
    <div className="mx-auto max-w-6xl space-y-6 px-4 py-8 sm:px-6 sm:py-10">
      <div className="flex flex-wrap items-end justify-between gap-4 border-b border-stone-200 pb-6">
        <div>
          <Badge tone="brand">
            {isAuthenticated ? "Saved Customer Cart" : "Guest Browser Cart"}
          </Badge>
          <h1 className="mt-2.5 text-3xl font-bold tracking-tight text-stone-900">
            Your Shopping Cart
          </h1>
          <p className="mt-1 text-sm text-stone-600">
            Live backend pricing, transparent Irish Re-turn DRS deposits, and item-level change
            checks.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          {isAuthenticated ? (
            <>
              <span className="text-xs font-medium text-stone-700">
                Signed in as{" "}
                <span className="font-semibold text-stone-900">
                  {customer.profile
                    ? `${customer.profile.first_name} ${customer.profile.last_name}`
                    : customer.user?.email}
                </span>
              </span>
              <Button
                type="button"
                variant="secondary"
                disabled={isMutating}
                onClick={() => void logoutCustomer()}
                className="min-h-9 px-3 py-1.5 text-xs"
              >
                Sign Out
              </Button>
            </>
          ) : (
            <Link
              href="/account?next=/cart"
              className="inline-flex min-h-10 items-center justify-center rounded-lg border border-brand-600 bg-brand-50 px-4 py-2 text-xs font-semibold text-brand-900 hover:bg-brand-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
            >
              Sign in or Create Account to Sync Cart
            </Link>
          )}
        </div>
      </div>

      {isAuthenticated && (pendingMergeError || pendingGuestCount > 0) ? (
        <div
          role="alert"
          className="flex flex-wrap items-start justify-between gap-4 rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-950"
        >
          <div className="space-y-1">
            <p className="font-bold">Browser cart merge pending</p>
            <p className="text-xs">
              {pendingMergeError ??
                `You have ${pendingGuestCount} local item(s) saved in this browser that have not been merged into your account cart yet.`}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button
              type="button"
              variant="primary"
              disabled={isMutating}
              onClick={() => void retryGuestMerge()}
              className="min-h-9 px-3 py-1.5 text-xs"
            >
              Retry Cart Merge
            </Button>
            {pendingMergeError ? (
              <Button
                type="button"
                variant="ghost"
                onClick={dismissPendingMergeError}
                className="min-h-9 px-2.5 py-1.5 text-xs"
              >
                Dismiss
              </Button>
            ) : null}
          </div>
        </div>
      ) : null}

      {mergeNotices.length > 0 ? (
        <div
          role="status"
          className="flex flex-wrap items-start justify-between gap-4 rounded-xl border border-brand-600/20 bg-brand-50 p-4 text-sm text-brand-950"
        >
          <div className="space-y-1">
            <p className="font-bold">Guest cart merged into your account</p>
            <ul className="list-disc space-y-0.5 pl-5 text-xs">
              {mergeNotices.map((notice) => (
                <li key={`${notice.product_id}-${notice.code}`}>{notice.message}</li>
              ))}
            </ul>
          </div>
          <Button
            type="button"
            variant="ghost"
            onClick={dismissMergeNotices}
            className="min-h-8 px-2.5 py-1 text-xs"
          >
            Dismiss
          </Button>
        </div>
      ) : null}

      {errorMessage || actionError ? (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800"
        >
          <span>{errorMessage || actionError}</span>
          <Button
            type="button"
            variant="secondary"
            onClick={() => {
              setActionError(null);
              void refreshCart();
            }}
          >
            Retry
          </Button>
        </div>
      ) : null}

      {!cart || cart.items.length === 0 ? (
        <Card className="p-8 text-center">
          <h2 className="text-lg font-bold text-stone-900">Your shopping cart is empty</h2>
          <p className="mt-1.5 text-sm text-stone-600">
            Browse Irish groceries to add items by unit or weight, compare VAT &amp; DRS deposits,
            and set substitution preferences.
          </p>
          <div className="mt-5">
            <Link
              href="/catalogue"
              className="inline-flex min-h-11 items-center justify-center rounded-lg bg-brand-600 px-5 py-2.5 text-sm font-semibold text-white shadow-sm hover:bg-brand-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
            >
              Browse Catalogue
            </Link>
          </div>
        </Card>
      ) : (
        <div className="grid gap-8 lg:grid-cols-[1fr_340px] lg:items-start">
          <div className="space-y-4">
            <div className="rounded-xl border border-stone-200 bg-stone-50 px-4 py-3 text-xs text-stone-700">
              Stock availability is advisory — items are not reserved until you proceed through
              checkout.
            </div>

            {cart.items.map((item) => (
              <CartItemRow
                key={item.product_id}
                item={item}
                isMutating={isMutating}
                onUpdateItem={(pid, updates, unit) =>
                  updateItem(pid, updates, { pricingUnit: unit })
                }
                onRemoveItem={removeItem}
              />
            ))}
          </div>

          <aside>
            <Card className="space-y-4 p-5 sm:p-6">
              <h2 className="text-lg font-bold text-stone-900">Order Summary</h2>

              <dl className="space-y-2.5 text-sm">
                <div className="flex items-center justify-between text-stone-700">
                  <dt>Merchandise subtotal (incl. VAT)</dt>
                  <dd className="font-semibold text-stone-900">
                    {formatEur(cart.subtotal_incl_vat)}
                  </dd>
                </div>

                {hasPositiveDecimal(cart.discount_amount) ? (
                  <div className="flex items-center justify-between text-brand-700">
                    <dt>Promo discount{cart.promo_code ? ` (${cart.promo_code})` : ""}</dt>
                    <dd className="font-semibold">-{formatEur(cart.discount_amount)}</dd>
                  </div>
                ) : null}

                <div className="flex items-center justify-between text-stone-700">
                  <dt>Re-turn DRS deposits (0% VAT)</dt>
                  <dd className="font-semibold text-amber-900">
                    {formatEur(cart.deposit_total)}
                  </dd>
                </div>

                {cart.tax_config_confirmed && cart.vat_total !== null ? (
                  <div className="space-y-1 border-t border-stone-100 pt-2.5 text-xs text-stone-600">
                    <div className="flex items-center justify-between font-medium text-stone-700">
                      <dt>Estimated VAT included</dt>
                      <dd>{formatEur(cart.vat_total)}</dd>
                    </div>
                    {cart.vat_buckets.map((bucket) => (
                      <div key={bucket.vat_rate} className="flex items-center justify-between pl-2">
                        <dt>{formatVatPercent(bucket.vat_rate)} VAT rate</dt>
                        <dd>{formatEur(bucket.merchandise_vat_amount)}</dd>
                      </div>
                    ))}
                  </div>
                ) : (
                  <p className="border-t border-stone-100 pt-2.5 text-xs text-stone-500">
                    Final VAT breakdown is confirmed prior to checkout once store tax settings are
                    finalized.
                  </p>
                )}

                <div className="flex items-center justify-between border-t border-stone-200 pt-3 text-base font-bold text-stone-900">
                  <dt>Estimated total</dt>
                  <dd>{formatEur(cart.estimated_total_incl_vat)}</dd>
                </div>
              </dl>

              <div className="space-y-2.5 border-t border-stone-100 pt-3">
                {isAuthenticated ? (
                  <>
                    <form onSubmit={handlePromoSubmit} className="space-y-2">
                      <label
                        htmlFor="cart-promo-code"
                        className="block text-xs font-semibold text-stone-700"
                      >
                        Promo code
                      </label>
                      <div className="flex gap-2">
                        <input
                          id="cart-promo-code"
                          type="text"
                          value={promoCodeInput}
                          maxLength={40}
                          placeholder="e.g. SAVE5"
                          disabled={isMutating}
                          onChange={(event) => {
                            setPromoCodeInput(event.target.value);
                            setPromoFeedbackError(null);
                          }}
                          className="h-10 min-w-0 flex-1 rounded-lg border border-stone-300 bg-white px-3 text-sm text-stone-900 placeholder:text-stone-400 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
                        />
                        <Button
                          type="submit"
                          variant="secondary"
                          disabled={isMutating || !promoCodeInput.trim()}
                          className="min-h-10 shrink-0 px-3.5 text-xs"
                        >
                          Apply
                        </Button>
                      </div>
                    </form>

                    {cart.promo_code ? (
                      <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-brand-600/20 bg-brand-50 px-3 py-2 text-xs">
                        <div className="flex items-center gap-2">
                          <Badge tone="brand">{cart.promo_code}</Badge>
                          <span className="font-medium text-brand-900">Applied</span>
                        </div>
                        <button
                          type="button"
                          disabled={isMutating}
                          onClick={() => void handlePromoRemove()}
                          aria-label="Remove promo"
                          className="font-semibold text-stone-700 underline hover:text-stone-900 disabled:opacity-50"
                        >
                          Remove
                        </button>
                      </div>
                    ) : null}

                    {cart.promo_warning ? (
                      <p
                        role="status"
                        className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs font-medium text-amber-900"
                      >
                        {cart.promo_warning}
                      </p>
                    ) : null}

                    {promoFeedbackError ? (
                      <p
                        role="alert"
                        className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs font-medium text-red-800"
                      >
                        {promoFeedbackError}
                      </p>
                    ) : null}
                  </>
                ) : (
                  <p className="text-xs text-stone-600">
                    Sign in to apply a promo code and proceed to checkout.
                  </p>
                )}

                {activePromos.length > 0 ? (
                  <div className="space-y-2 border-t border-stone-100 pt-2.5">
                    <p className="text-xs font-semibold uppercase tracking-wide text-stone-600">
                      Available Offers
                    </p>
                    <ul className="space-y-2">
                      {activePromos.map((offer) => {
                        const offerSummary =
                          offer.discount_type === "PERCENTAGE"
                            ? `${Number(offer.discount_value)}% off${
                                offer.max_discount_eur
                                  ? ` (max €${Number(offer.max_discount_eur).toFixed(2)})`
                                  : ""
                              }`
                            : `€${Number(offer.discount_value).toFixed(2)} off`;
                        const alreadyApplied = cart.promo_code === offer.code;
                        return (
                          <li
                            key={offer.id}
                            className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-stone-200 bg-stone-50/70 px-3 py-2 text-xs"
                          >
                            <div className="space-y-0.5">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="font-mono font-bold text-stone-900">
                                  {offer.code}
                                </span>
                                <span className="font-medium text-stone-700">{offerSummary}</span>
                              </div>
                              <p className="text-[11px] text-stone-500">
                                Min {formatEur(offer.min_order_eur)}
                                {offer.remaining_uses_for_customer !== null &&
                                offer.remaining_uses_for_customer !== undefined
                                  ? ` · ${offer.remaining_uses_for_customer} left`
                                  : ""}
                              </p>
                            </div>
                            {isAuthenticated ? (
                              offer.eligible_for_customer ? (
                                <Button
                                  type="button"
                                  variant="secondary"
                                  disabled={isMutating || alreadyApplied}
                                  onClick={() => void handleApplyOfferCode(offer.code)}
                                  className="min-h-8 px-2.5 py-1 text-xs"
                                >
                                  {alreadyApplied ? "In Cart" : `Use ${offer.code}`}
                                </Button>
                              ) : (
                                <Badge tone="neutral">Limit reached</Badge>
                              )
                            ) : null}
                          </li>
                        );
                      })}
                    </ul>
                  </div>
                ) : null}
              </div>

              {cart.has_warnings ? (
                <p className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs font-medium text-amber-900">
                  Review item price or stock notices before checkout.
                </p>
              ) : null}

              <div className="space-y-2.5 border-t border-stone-100 pt-3">
                <p className="text-xs text-stone-500">
                  Choose home delivery or store collection and book your slot on the next step.
                </p>

                <div className="flex flex-col gap-2">
                  {!isAuthenticated ? (
                    <Link
                      href="/account?next=/checkout"
                      className="inline-flex min-h-11 items-center justify-center rounded-lg bg-brand-600 px-4 py-2.5 text-sm font-semibold text-white shadow-sm hover:bg-brand-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2"
                    >
                      Sign in to Checkout
                    </Link>
                  ) : hasCheckoutBlockers ? (
                    <Button type="button" variant="primary" disabled className="min-h-11 w-full">
                      Proceed to Checkout
                    </Button>
                  ) : (
                    <Link
                      href="/checkout"
                      className="inline-flex min-h-11 items-center justify-center rounded-lg bg-brand-600 px-4 py-2.5 text-sm font-semibold text-white shadow-sm hover:bg-brand-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2"
                    >
                      Proceed to Checkout
                    </Link>
                  )}

                  <Link
                    href="/catalogue"
                    className="inline-flex min-h-10 items-center justify-center rounded-lg border border-stone-300 bg-white px-4 py-2 text-sm font-semibold text-stone-900 hover:bg-stone-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
                  >
                    Continue Shopping
                  </Link>
                  <Button
                    type="button"
                    variant="ghost"
                    disabled={isMutating}
                    onClick={async () => {
                      const res = await clearCart();
                      if (!res.ok) {
                        setActionError(res.error ?? "Unable to clear cart.");
                      }
                    }}
                    className="min-h-10 text-red-700 hover:bg-red-50 hover:text-red-900"
                  >
                    Clear Cart
                  </Button>
                </div>
              </div>
            </Card>
          </aside>
        </div>
      )}
    </div>
  );
}
