"use client";

import Link from "next/link";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { useOptionalStorefrontCart } from "@/components/storefront/cart-provider";
import { formatEur } from "@/components/storefront/catalogue-helpers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { formatSlotCutoffTime } from "@/lib/checkout/helpers";
import {
  loadStripeClient,
  type StripeElementsInstance,
  type StripeJsInstance,
} from "@/lib/checkout/stripe-loader";
import type { CheckoutPaymentConfigResponse } from "@/lib/checkout/types";
import type { OrderDetailResponse, OrderStatus, PaymentStatus } from "@/lib/orders/types";

export interface OrderPaymentPanelProps {
  orderId: string;
  orderNumber: string;
  totalAmount: string;
  clientSecret?: string | null;
  paymentConfig: CheckoutPaymentConfigResponse | null;
  paymentStatus: PaymentStatus | string;
  orderStatus: OrderStatus | string;
  reservationExpiresAt?: string | null;
  onOrderConverged: (order: OrderDetailResponse) => void;
}

async function readErrorInfo(
  response: Response,
  fallback: string,
): Promise<{ code: string | null; message: string }> {
  try {
    const payload = (await response.json()) as { error?: { code?: string; message?: string } };
    return {
      code: payload.error?.code ?? null,
      message: payload.error?.message || fallback,
    };
  } catch {
    // Keep fallback error
  }
  return { code: null, message: fallback };
}

export function OrderPaymentPanel({
  orderId,
  orderNumber,
  totalAmount,
  clientSecret,
  paymentConfig,
  paymentStatus,
  orderStatus,
  reservationExpiresAt,
  onOrderConverged,
}: OrderPaymentPanelProps) {
  const cartCtx = useOptionalStorefrontCart();
  const containerRef = useRef<HTMLDivElement | null>(null);
  const stripeRef = useRef<StripeJsInstance | null>(null);
  const elementsRef = useRef<StripeElementsInstance | null>(null);

  const [stripeReady, setStripeReady] = useState(false);
  const [stripeLoadError, setStripeLoadError] = useState<string | null>(null);
  const [paymentError, setPaymentError] = useState<string | null>(null);
  const [reservationExpired, setReservationExpired] = useState(false);
  const [isProcessing, setIsProcessing] = useState(false);

  const isStripeMode = paymentConfig?.payment_mode === "STRIPE";
  const isLocalSimulated =
    paymentConfig?.payment_mode === "LOCAL_SIMULATED" && paymentConfig.local_simulation_enabled;

  useEffect(() => {
    if (
      !isStripeMode ||
      !paymentConfig?.stripe_publishable_key ||
      !clientSecret ||
      !containerRef.current
    ) {
      return;
    }

    let cancelled = false;
    let mountedElement: { unmount?: () => void; destroy?: () => void } | null = null;
    setStripeReady(false);
    setStripeLoadError(null);

    void loadStripeClient(paymentConfig.stripe_publishable_key)
      .then((stripe) => {
        if (cancelled || !containerRef.current) {
          return;
        }
        const elements = stripe.elements({
          clientSecret,
          appearance: { theme: "stripe" },
        });
        const paymentElement = elements.create("payment", { layout: "tabs" });
        paymentElement.mount(containerRef.current);
        stripeRef.current = stripe;
        elementsRef.current = elements;
        mountedElement = paymentElement;
        setStripeReady(true);
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setStripeLoadError(
            err instanceof Error ? err.message : "Unable to initialize Stripe payment form.",
          );
        }
      });

    return () => {
      cancelled = true;
      stripeRef.current = null;
      elementsRef.current = null;
      try {
        mountedElement?.destroy?.();
      } catch {
        mountedElement?.unmount?.();
      }
    };
  }, [clientSecret, isStripeMode, paymentConfig?.stripe_publishable_key]);

  async function syncPaymentWithBackend() {
    setPaymentError(null);
    setIsProcessing(true);
    try {
      const resp = await fetch(`/api/orders/${orderId}/sync-payment`, {
        method: "POST",
      });
      if (resp.status === 401) {
        void cartCtx?.markSessionExpired();
        setPaymentError("Your session has expired. Please sign in again.");
        return;
      }
      if (!resp.ok) {
        const info = await readErrorInfo(resp, "Unable to verify payment status right now.");
        if (info.code === "RESERVATION_EXPIRED" || info.code === "RESERVATION_NOT_ACTIVE") {
          setReservationExpired(true);
        }
        setPaymentError(info.message);
        return;
      }
      onOrderConverged((await resp.json()) as OrderDetailResponse);
    } catch {
      setPaymentError("Network error while verifying payment status.");
    } finally {
      setIsProcessing(false);
    }
  }

  async function handleStripeSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!stripeRef.current || !elementsRef.current) {
      return;
    }

    setPaymentError(null);
    setIsProcessing(true);
    try {
      const returnUrl = `${window.location.origin}/checkout?order_id=${encodeURIComponent(orderId)}`;
      const result = await stripeRef.current.confirmPayment({
        elements: elementsRef.current,
        confirmParams: { return_url: returnUrl },
        redirect: "if_required",
      });

      if (result.error) {
        setPaymentError(result.error.message ?? "Payment authorization failed. Please try again.");
        return;
      }

      await syncPaymentWithBackend();
    } catch {
      setPaymentError("Unexpected error while submitting payment.");
    } finally {
      setIsProcessing(false);
    }
  }

  async function handleLocalSimulation(outcome: "succeeded" | "canceled") {
    setPaymentError(null);
    setIsProcessing(true);
    try {
      const resp = await fetch(`/api/orders/${orderId}/simulate-payment`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ outcome }),
      });
      if (resp.status === 401) {
        void cartCtx?.markSessionExpired();
        setPaymentError("Your session has expired. Please sign in again.");
        return;
      }
      if (!resp.ok) {
        const info = await readErrorInfo(
          resp,
          "Unable to run local payment simulation right now.",
        );
        if (info.code === "RESERVATION_EXPIRED" || info.code === "RESERVATION_NOT_ACTIVE") {
          setReservationExpired(true);
        }
        setPaymentError(info.message);
        return;
      }
      onOrderConverged((await resp.json()) as OrderDetailResponse);
    } catch {
      setPaymentError("Network error while simulating payment.");
    } finally {
      setIsProcessing(false);
    }
  }

  return (
    <Card className="space-y-4 p-5 sm:p-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <Badge tone="amber">{orderStatus}</Badge>
          <h2 className="mt-2 text-lg font-bold text-stone-900">
            Complete Payment for {orderNumber}
          </h2>
          <p className="mt-0.5 text-xs text-stone-600">
            Total due: <span className="font-bold text-stone-900">{formatEur(totalAmount)}</span> ·
            Payment status: <span className="font-semibold">{paymentStatus}</span>
          </p>
        </div>

        {reservationExpiresAt ? (
          <span className="text-xs font-medium text-stone-600">
            Hold expires {formatSlotCutoffTime(reservationExpiresAt)}
          </span>
        ) : null}
      </div>

      {isStripeMode ? (
        clientSecret ? (
          <form onSubmit={handleStripeSubmit} className="space-y-4">
            <div
              ref={containerRef}
              className="min-h-16 rounded-xl border border-stone-200 bg-white p-3"
            />

            {stripeLoadError ? (
              <p
                role="alert"
                className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs font-medium text-red-800"
              >
                {stripeLoadError}
              </p>
            ) : null}

            <div className="flex flex-wrap items-center gap-3">
              <Button
                type="submit"
                variant="primary"
                disabled={!stripeReady || isProcessing || reservationExpired}
                className="min-h-11"
              >
                {isProcessing ? "Authorizing Payment..." : `Pay ${formatEur(totalAmount)}`}
              </Button>
              <Button
                type="button"
                variant="secondary"
                disabled={isProcessing}
                onClick={() => void syncPaymentWithBackend()}
                className="min-h-11"
              >
                Verify Payment Status
              </Button>
            </div>
          </form>
        ) : (
          <div className="space-y-3 rounded-xl border border-stone-200 bg-stone-50 p-4 text-xs text-stone-700">
            <p>
              Payment authorization is pending. Verify the latest Stripe payment state or return to
              your order tracking page.
            </p>
            <Button
              type="button"
              variant="primary"
              disabled={isProcessing}
              onClick={() => void syncPaymentWithBackend()}
            >
              {isProcessing ? "Checking..." : "Verify Payment Status"}
            </Button>
          </div>
        )
      ) : isLocalSimulated ? (
        <div className="space-y-3 rounded-xl border border-stone-200 bg-stone-50 p-4">
          <div className="space-y-1">
            <p className="text-sm font-bold text-stone-900">
              Local Development Payment Simulator
            </p>
            <p className="text-xs text-stone-600">
              Simulate Stripe authorization outcome in local development before syncing the
              order state.
            </p>
          </div>

          <div className="flex flex-wrap gap-2.5">
            <Button
              type="button"
              variant="primary"
              disabled={isProcessing || reservationExpired}
              onClick={() => void handleLocalSimulation("succeeded")}
            >
              {isProcessing ? "Processing..." : "Complete Simulated Payment"}
            </Button>
            <Button
              type="button"
              variant="secondary"
              disabled={isProcessing || reservationExpired}
              onClick={() => void handleLocalSimulation("canceled")}
            >
              Cancel Simulated Payment
            </Button>
            <Button
              type="button"
              variant="ghost"
              disabled={isProcessing}
              onClick={() => void syncPaymentWithBackend()}
            >
              Verify Payment Status
            </Button>
          </div>
        </div>
      ) : (
        <div className="space-y-3 rounded-xl border border-amber-200 bg-amber-50 p-4 text-xs text-amber-950">
          <p>Payment verification is required to finalize this order.</p>
          <Button
            type="button"
            variant="secondary"
            disabled={isProcessing}
            onClick={() => void syncPaymentWithBackend()}
          >
            Verify Payment Status
          </Button>
        </div>
      )}

      {paymentError ? (
        <div
          role="alert"
          className="space-y-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2.5 text-xs font-medium text-red-800"
        >
          <p>{paymentError}</p>
          {reservationExpired ? (
            <div className="flex flex-wrap items-center gap-3 pt-1">
              <Link
                href="/catalogue"
                className="inline-flex min-h-9 items-center justify-center rounded-md bg-brand-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-brand-700"
              >
                Browse Catalogue to Reorder
              </Link>
              <Link
                href={`/orders/${orderId}`}
                className="inline-flex min-h-9 items-center justify-center rounded-md border border-red-300 bg-white px-3 py-1.5 text-xs font-semibold text-red-900 hover:bg-red-100"
              >
                View Order Status
              </Link>
            </div>
          ) : null}
        </div>
      ) : null}
    </Card>
  );
}
