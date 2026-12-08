"use client";

import { useState, type FormEvent } from "react";
import {
  formatEur,
  formatVatPercent,
  hasPositiveDecimal,
} from "@/components/storefront/catalogue-helpers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type { CartActionResult } from "@/components/storefront/cart-provider";
import type { CartResponse } from "@/lib/cart/types";
import type {
  CheckoutPaymentConfigResponse,
  CheckoutPreviewResponse,
  FulfilmentType,
} from "@/lib/checkout/types";
import type { LoyaltyAccountSummaryResponse } from "@/lib/loyalty/types";

export interface CheckoutSummarySidebarProps {
  cart: CartResponse;
  fulfilmentType: FulfilmentType;
  preview: CheckoutPreviewResponse | null;
  previewLoading: boolean;
  previewError: string | null;
  paymentConfig: CheckoutPaymentConfigResponse | null;
  isMutatingCart: boolean;
  isSubmittingConfirm: boolean;
  confirmError: string | null;
  canConfirm: boolean;
  onApplyPromo: (code: string) => Promise<CartActionResult>;
  onRemovePromo: () => Promise<CartActionResult>;
  onConfirmOrder: () => void;
  loyaltyAccount?: LoyaltyAccountSummaryResponse | null;
  loyaltyPointsToRedeem?: number;
  onApplyLoyaltyPoints?: (points: number) => void;
  onClearLoyaltyPoints?: () => void;
}

export function CheckoutSummarySidebar({
  cart,
  fulfilmentType,
  preview,
  previewLoading,
  previewError,
  paymentConfig,
  isMutatingCart,
  isSubmittingConfirm,
  confirmError,
  canConfirm,
  onApplyPromo,
  onRemovePromo,
  onConfirmOrder,
  loyaltyAccount = null,
  loyaltyPointsToRedeem = 0,
  onApplyLoyaltyPoints,
  onClearLoyaltyPoints,
}: CheckoutSummarySidebarProps) {
  const [promoInput, setPromoInput] = useState("");
  const [promoError, setPromoError] = useState<string | null>(null);
  const [pointsInput, setPointsInput] = useState(
    loyaltyPointsToRedeem > 0 ? String(loyaltyPointsToRedeem) : "",
  );

  const subtotal = preview?.subtotal_incl_vat ?? cart.subtotal_incl_vat;
  const discount = preview?.discount_amount ?? cart.discount_amount;
  const loyaltyDiscount = preview?.loyalty_discount_amount ?? "0.00";
  const depositTotal = preview?.deposit_total ?? cart.deposit_total;
  const vatTotal = preview?.vat_total ?? cart.vat_total;
  const vatBuckets = preview?.vat_buckets ?? cart.vat_buckets;
  const totalAmount = preview?.total_amount ?? cart.estimated_total_incl_vat;
  const appliedPromo = preview?.promo_code ?? cart.promo_code;
  const deliveryFee = preview?.delivery_fee_incl_vat;
  const deliveryFeeVat = preview?.delivery_fee_vat;
  const availableLoyaltyPoints =
    preview?.loyalty_available_points ?? loyaltyAccount?.redeemable_points ?? 0;
  const maxRedeemablePoints = preview?.loyalty_max_redeemable_points ?? 0;
  const loyaltyEnabled =
    preview?.loyalty_program_enabled ?? loyaltyAccount?.config.is_enabled ?? false;

  async function handlePromoSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setPromoError(null);
    const result = await onApplyPromo(promoInput);
    if (!result.ok) {
      setPromoError(result.error ?? "Unable to apply promo code.");
      return;
    }
    setPromoInput("");
  }

  async function handlePromoRemove() {
    setPromoError(null);
    const result = await onRemovePromo();
    if (!result.ok) {
      setPromoError(result.error ?? "Unable to remove promo code.");
    }
  }

  return (
    <aside>
      <Card className="space-y-4 p-5 sm:p-6">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-lg font-bold text-stone-900">Order Summary</h2>
          {preview ? <Badge tone="brand">Live Quote</Badge> : <Badge tone="neutral">Estimate</Badge>}
        </div>

        <dl className="space-y-2.5 text-sm">
          <div className="flex items-center justify-between text-stone-700">
            <dt>Merchandise subtotal (incl. VAT)</dt>
            <dd className="font-semibold text-stone-900">{formatEur(subtotal)}</dd>
          </div>

          {hasPositiveDecimal(discount) ? (
            <div className="flex items-center justify-between text-brand-700">
              <dt>Promo discount{appliedPromo ? ` (${appliedPromo})` : ""}</dt>
              <dd className="font-semibold">-{formatEur(discount)}</dd>
            </div>
          ) : null}

          {hasPositiveDecimal(loyaltyDiscount) ? (
            <div className="flex items-center justify-between text-brand-700">
              <dt>Loyalty points discount ({preview?.loyalty_points_to_redeem ?? loyaltyPointsToRedeem} pts)</dt>
              <dd className="font-semibold">-{formatEur(loyaltyDiscount)}</dd>
            </div>
          ) : null}

          {preview ? (
            <div className="flex items-center justify-between text-stone-700">
              <dt>
                {fulfilmentType === "DELIVERY" ? "Delivery fee" : "Collection fee"}
                {preview.free_delivery_applied ? " (Free threshold met)" : ""}
              </dt>
              <dd className="font-semibold text-stone-900">
                {hasPositiveDecimal(deliveryFee) ? formatEur(deliveryFee!) : "€0.00"}
              </dd>
            </div>
          ) : null}

          <div className="flex items-center justify-between text-stone-700">
            <dt>Re-turn DRS deposits (0% VAT)</dt>
            <dd className="font-semibold text-amber-900">{formatEur(depositTotal)}</dd>
          </div>

          {vatTotal !== null ? (
            <div className="space-y-1 border-t border-stone-100 pt-2.5 text-xs text-stone-600">
              <div className="flex items-center justify-between font-medium text-stone-700">
                <dt>Total VAT included</dt>
                <dd>{formatEur(vatTotal)}</dd>
              </div>
              {vatBuckets.map((bucket) => (
                <div key={bucket.vat_rate} className="flex items-center justify-between pl-2">
                  <dt>{formatVatPercent(bucket.vat_rate)} merchandise VAT</dt>
                  <dd>{formatEur(bucket.merchandise_vat_amount)}</dd>
                </div>
              ))}
              {hasPositiveDecimal(deliveryFeeVat) ? (
                <div className="flex items-center justify-between pl-2">
                  <dt>Delivery fee VAT</dt>
                  <dd>{formatEur(deliveryFeeVat!)}</dd>
                </div>
              ) : null}
            </div>
          ) : null}

          <div className="flex items-center justify-between border-t border-stone-200 pt-3 text-base font-bold text-stone-900">
            <dt>{preview ? "Total due" : "Estimated total"}</dt>
            <dd>{formatEur(totalAmount)}</dd>
          </div>

          {preview && loyaltyEnabled && preview.estimated_points_earned > 0 ? (
            <div className="flex items-center justify-between text-xs font-medium text-brand-800">
              <dt>Estimated points earned (on delivery/collection)</dt>
              <dd className="font-bold">+{preview.estimated_points_earned} pts</dd>
            </div>
          ) : null}
        </dl>

        <div className="space-y-2 border-t border-stone-100 pt-3">
          <form onSubmit={handlePromoSubmit} className="space-y-2">
            <label
              htmlFor="checkout-promo-code"
              className="block text-xs font-semibold text-stone-700"
            >
              Promo code
            </label>
            <div className="flex gap-2">
              <input
                id="checkout-promo-code"
                type="text"
                value={promoInput}
                maxLength={40}
                placeholder="e.g. SAVE5"
                disabled={isMutatingCart || isSubmittingConfirm}
                onChange={(event) => {
                  setPromoInput(event.target.value);
                  setPromoError(null);
                }}
                className="h-10 min-w-0 flex-1 rounded-lg border border-stone-300 bg-white px-3 text-sm text-stone-900 placeholder:text-stone-400 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              />
              <Button
                type="submit"
                variant="secondary"
                disabled={isMutatingCart || isSubmittingConfirm || !promoInput.trim()}
                className="min-h-10 shrink-0 px-3.5 text-xs"
              >
                Apply
              </Button>
            </div>
          </form>

          {appliedPromo ? (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-brand-600/20 bg-brand-50 px-3 py-2 text-xs">
              <div className="flex items-center gap-2">
                <Badge tone="brand">{appliedPromo}</Badge>
                <span className="font-medium text-brand-900">Applied</span>
              </div>
              <button
                type="button"
                disabled={isMutatingCart || isSubmittingConfirm}
                onClick={() => void handlePromoRemove()}
                aria-label="Remove promo"
                className="font-semibold text-stone-700 underline hover:text-stone-900 disabled:opacity-50"
              >
                Remove
              </button>
            </div>
          ) : null}

          {promoError ? (
            <p
              role="alert"
              className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs font-medium text-red-800"
            >
              {promoError}
            </p>
          ) : null}
        </div>

        {onApplyLoyaltyPoints && (loyaltyEnabled || availableLoyaltyPoints > 0 || loyaltyPointsToRedeem > 0) ? (
          <div className="space-y-2 border-t border-stone-100 pt-3">
            <div className="flex items-center justify-between text-xs">
              <label htmlFor="checkout-loyalty-points" className="font-semibold text-stone-700">
                Redeem loyalty points
              </label>
              <span className="text-stone-500">Available: {availableLoyaltyPoints} pts</span>
            </div>
            <div className="flex gap-2">
              <input
                id="checkout-loyalty-points"
                type="number"
                min={0}
                value={pointsInput}
                disabled={isMutatingCart || isSubmittingConfirm}
                placeholder={maxRedeemablePoints > 0 ? `Up to ${maxRedeemablePoints}` : "Points"}
                onChange={(event) => setPointsInput(event.target.value)}
                className="h-10 min-w-0 flex-1 rounded-lg border border-stone-300 bg-white px-3 text-sm text-stone-900 placeholder:text-stone-400 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              />
              <Button
                type="button"
                variant="secondary"
                disabled={
                  isMutatingCart ||
                  isSubmittingConfirm ||
                  !pointsInput.trim() ||
                  Number.parseInt(pointsInput, 10) <= 0
                }
                onClick={() => {
                  const parsed = Number.parseInt(pointsInput, 10);
                  if (Number.isFinite(parsed) && parsed > 0) {
                    onApplyLoyaltyPoints(parsed);
                  }
                }}
                className="min-h-10 shrink-0 px-3.5 text-xs"
              >
                Apply Points
              </Button>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              {maxRedeemablePoints > 0 ? (
                <button
                  type="button"
                  disabled={isMutatingCart || isSubmittingConfirm}
                  onClick={() => {
                    setPointsInput(String(maxRedeemablePoints));
                    onApplyLoyaltyPoints(maxRedeemablePoints);
                  }}
                  className="font-semibold text-brand-700 underline hover:text-brand-900"
                >
                  Use max ({maxRedeemablePoints} pts)
                </button>
              ) : (
                <span className="text-[11px] text-stone-500">
                  {loyaltyAccount?.config.min_redeem_points
                    ? `Min ${loyaltyAccount.config.min_redeem_points} pts required`
                    : ""}
                </span>
              )}
              {loyaltyPointsToRedeem > 0 && onClearLoyaltyPoints ? (
                <button
                  type="button"
                  disabled={isMutatingCart || isSubmittingConfirm}
                  onClick={() => {
                    setPointsInput("");
                    onClearLoyaltyPoints();
                  }}
                  className="font-semibold text-stone-700 underline hover:text-stone-900"
                >
                  Clear points
                </button>
              ) : null}
            </div>
          </div>
        ) : null}

        {previewLoading ? (
          <p className="text-xs font-medium text-stone-500">Calculating authoritative totals...</p>
        ) : null}

        {previewError ? (
          <p
            role="alert"
            className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs font-medium text-red-800"
          >
            {previewError}
          </p>
        ) : null}

        {preview && !preview.meets_min_order ? (
          <p
            role="alert"
            className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs font-medium text-amber-950"
          >
            A minimum order of {formatEur(preview.min_order_eur)} in merchandise is required before
            checkout.
          </p>
        ) : null}

        {preview && !preview.tax_config_confirmed ? (
          <p
            role="alert"
            className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs font-medium text-amber-950"
          >
            Store tax settings must be confirmed by an administrator before orders can be placed.
          </p>
        ) : null}

        {paymentConfig?.payment_mode === "UNCONFIGURED" ? (
          <p
            role="alert"
            className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs font-medium text-amber-950"
          >
            Online payments are currently unavailable in this environment.
          </p>
        ) : null}

        {confirmError ? (
          <p
            role="alert"
            className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs font-medium text-red-800"
          >
            {confirmError}
          </p>
        ) : null}

        <Button
          type="button"
          variant="primary"
          disabled={!canConfirm || isSubmittingConfirm}
          onClick={onConfirmOrder}
          className="min-h-11 w-full"
        >
          {isSubmittingConfirm ? "Creating Order..." : "Place Order & Pay"}
        </Button>

        {paymentConfig?.payment_mode === "LOCAL_SIMULATED" &&
        paymentConfig.local_simulation_enabled ? (
          <p className="text-[11px] text-stone-500">
            Local development payment simulation is enabled for this order.
          </p>
        ) : null}
      </Card>
    </aside>
  );
}
