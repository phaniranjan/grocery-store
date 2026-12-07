"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { useOptionalStorefrontCart } from "@/components/storefront/cart-provider";
import {
  formatEur,
  formatVatPercent,
  hasPositiveDecimal,
} from "@/components/storefront/catalogue-helpers";
import { OrderPaymentPanel } from "@/components/storefront/order-payment-panel";
import { OrderReturnsRefundsPanel } from "@/components/storefront/order-returns-refunds-panel";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  formatSlotCutoffTime,
  formatSlotDateHeading,
  formatSlotTimeWindow,
} from "@/lib/checkout/helpers";
import type { CheckoutPaymentConfigResponse } from "@/lib/checkout/types";
import {
  MAX_CANCEL_REASON_LENGTH,
  formatFulfilmentLabel,
  formatFulfilmentSubstatusLabel,
  formatOrderDateTime,
  formatOrderQuantity,
  formatOrderStatusLabel,
  formatPaymentStatusLabel,
  formatPickStatusLabel,
  formatSubstitutionPrefLabel,
  getCancellationState,
  getFulfilmentSubstatusTone,
  getOrderStatusTone,
  getPaymentStatusTone,
  getPickStatusTone,
  readOrderBffErrorMessage,
} from "@/lib/orders/helpers";
import type { OrderDetailResponse, OrderPaymentSessionResponse } from "@/lib/orders/types";

export interface OrderDetailWorkspaceProps {
  orderId: string;
}

export function OrderDetailWorkspace({ orderId }: OrderDetailWorkspaceProps) {
  const cartContext = useOptionalStorefrontCart();
  const authStatus = cartContext?.authStatus ?? "authenticated";

  const [order, setOrder] = useState<OrderDetailResponse | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [notFoundError, setNotFoundError] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [unauthorized, setUnauthorized] = useState(false);

  const [paymentConfig, setPaymentConfig] = useState<CheckoutPaymentConfigResponse | null>(null);
  const [paymentConfigLoaded, setPaymentConfigLoaded] = useState(false);
  const [paymentConfigLoading, setPaymentConfigLoading] = useState(false);
  const [paymentConfigError, setPaymentConfigError] = useState<string | null>(null);

  const [paymentSessionSecret, setPaymentSessionSecret] = useState<string | null>(null);
  const [paymentSessionLoaded, setPaymentSessionLoaded] = useState(false);
  const [paymentSessionError, setPaymentSessionError] = useState<string | null>(null);

  const [nowMs, setNowMs] = useState(() => Date.now());
  const [showCancelForm, setShowCancelForm] = useState(false);
  const [cancelReason, setCancelReason] = useState("");
  const [isCancelling, setIsCancelling] = useState(false);
  const [cancelError, setCancelError] = useState<string | null>(null);

  const orderRequestSeqRef = useRef(0);
  const configRequestSeqRef = useRef(0);
  const paymentSessionSeqRef = useRef(0);

  const loadOrder = useCallback(async () => {
    const requestId = ++orderRequestSeqRef.current;
    setIsLoading(true);
    setErrorMessage(null);
    setNotFoundError(false);
    setUnauthorized(false);

    try {
      const resp = await fetch(`/api/orders/${orderId}`, { cache: "no-store" });
      if (requestId !== orderRequestSeqRef.current) {
        return;
      }

      if (resp.status === 401) {
        setUnauthorized(true);
        setOrder(null);
        void cartContext?.markSessionExpired();
        return;
      }

      if (resp.status === 404) {
        setNotFoundError(true);
        setOrder(null);
        return;
      }

      if (!resp.ok) {
        setErrorMessage(
          await readOrderBffErrorMessage(resp, "Unable to load order details right now."),
        );
        return;
      }

      const payload = (await resp.json()) as OrderDetailResponse;
      if (requestId !== orderRequestSeqRef.current) {
        return;
      }
      setOrder(payload);
      setNowMs(Date.now());
    } catch {
      if (requestId === orderRequestSeqRef.current) {
        setErrorMessage("Network error while loading order details.");
      }
    } finally {
      if (requestId === orderRequestSeqRef.current) {
        setIsLoading(false);
      }
    }
  }, [orderId]);

  useEffect(() => {
    if (authStatus !== "authenticated") {
      orderRequestSeqRef.current += 1;
      setIsLoading(false);
      if (authStatus === "guest") {
        setOrder(null);
        setErrorMessage(null);
        setNotFoundError(false);
      }
      return;
    }

    void loadOrder();
    return () => {
      orderRequestSeqRef.current += 1;
    };
  }, [authStatus, loadOrder]);

  const loadPaymentConfig = useCallback(async () => {
    const requestId = ++configRequestSeqRef.current;
    setPaymentConfigLoading(true);
    setPaymentConfigError(null);

    try {
      const resp = await fetch("/api/checkout/config", { cache: "no-store" });
      if (requestId !== configRequestSeqRef.current) {
        return;
      }
      if (!resp.ok) {
        setPaymentConfig(null);
        setPaymentConfigError(
          await readOrderBffErrorMessage(resp, "Unable to load payment options right now."),
        );
        setPaymentConfigLoaded(true);
        return;
      }

      setPaymentConfig((await resp.json()) as CheckoutPaymentConfigResponse);
      setPaymentConfigError(null);
      setPaymentConfigLoaded(true);
    } catch {
      if (requestId === configRequestSeqRef.current) {
        setPaymentConfig(null);
        setPaymentConfigError("Network error while loading payment options.");
        setPaymentConfigLoaded(true);
      }
    } finally {
      if (requestId === configRequestSeqRef.current) {
        setPaymentConfigLoading(false);
      }
    }
  }, []);

  const loadPaymentSession = useCallback(async () => {
    const requestId = ++paymentSessionSeqRef.current;
    setPaymentSessionError(null);
    try {
      const resp = await fetch(`/api/orders/${orderId}/payment-session`, {
        method: "GET",
        cache: "no-store",
      });
      if (requestId !== paymentSessionSeqRef.current) {
        return;
      }
      if (resp.status === 401) {
        setUnauthorized(true);
        setOrder(null);
        void cartContext?.markSessionExpired();
        return;
      }
      if (!resp.ok) {
        setPaymentSessionSecret(null);
        setPaymentSessionError(
          await readOrderBffErrorMessage(resp, "Unable to retrieve payment retry session."),
        );
        setPaymentSessionLoaded(true);
        return;
      }
      const session = (await resp.json()) as OrderPaymentSessionResponse;
      if (requestId !== paymentSessionSeqRef.current) {
        return;
      }
      setPaymentSessionSecret(session.client_secret);
      setPaymentSessionError(null);
      setPaymentSessionLoaded(true);
    } catch {
      if (requestId === paymentSessionSeqRef.current) {
        setPaymentSessionSecret(null);
        setPaymentSessionError("Network error while retrieving payment session.");
        setPaymentSessionLoaded(true);
      }
    }
  }, [cartContext, orderId]);

  useEffect(() => {
    return () => {
      configRequestSeqRef.current += 1;
      paymentSessionSeqRef.current += 1;
    };
  }, []);

  useEffect(() => {
    if (authStatus !== "authenticated" || order?.status !== "PENDING_PAYMENT") {
      return;
    }
    if (paymentConfigLoaded) {
      return;
    }

    void loadPaymentConfig();
  }, [authStatus, loadPaymentConfig, order?.status, paymentConfigLoaded]);

  useEffect(() => {
    if (
      authStatus !== "authenticated" ||
      order?.status !== "PENDING_PAYMENT" ||
      !paymentConfigLoaded ||
      paymentConfig?.payment_mode !== "STRIPE"
    ) {
      return;
    }
    if (paymentSessionLoaded) {
      return;
    }

    void loadPaymentSession();
  }, [
    authStatus,
    loadPaymentSession,
    order?.status,
    paymentConfig?.payment_mode,
    paymentConfigLoaded,
    paymentSessionLoaded,
  ]);

  useEffect(() => {
    if (order?.status !== "CONFIRMED" || !order.slot?.cutoff_at) {
      return;
    }
    const cutoffMs = Date.parse(order.slot.cutoff_at);
    if (Number.isNaN(cutoffMs)) {
      return;
    }

    const currentNow = Date.now();
    if (currentNow >= cutoffMs) {
      setNowMs((prev) => (prev >= cutoffMs ? prev : currentNow));
      setShowCancelForm(false);
      return;
    }

    const delayMs = Math.min(30_000, Math.max(25, cutoffMs - currentNow + 20));
    const timerId = window.setTimeout(() => {
      const tickedNow = Date.now();
      setNowMs(tickedNow);
      if (tickedNow >= cutoffMs) {
        setShowCancelForm(false);
      }
    }, delayMs);

    return () => {
      window.clearTimeout(timerId);
    };
  }, [nowMs, order]);

  function handleOpenCancelForm() {
    const freshNow = Date.now();
    setNowMs(freshNow);
    if (order && !getCancellationState(order, freshNow).canCancel) {
      setShowCancelForm(false);
      setCancelError(null);
      return;
    }
    setCancelError(null);
    setShowCancelForm(true);
  }

  async function handleCancelSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const freshNow = Date.now();
    setNowMs(freshNow);
    if (order && !getCancellationState(order, freshNow).canCancel) {
      setShowCancelForm(false);
      setCancelError(null);
      return;
    }

    setCancelError(null);
    setIsCancelling(true);

    try {
      const trimmedReason = cancelReason.trim();
      const resp = await fetch(`/api/orders/${orderId}/cancel`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(trimmedReason ? { reason: trimmedReason } : {}),
      });

      if (resp.status === 401) {
        setUnauthorized(true);
        void cartContext?.markSessionExpired();
        return;
      }

      if (!resp.ok) {
        setCancelError(
          await readOrderBffErrorMessage(resp, "Unable to cancel this order right now."),
        );
        void loadOrder();
        return;
      }

      const updated = (await resp.json()) as OrderDetailResponse;
      setOrder(updated);
      setShowCancelForm(false);
      setCancelReason("");
    } catch {
      setCancelError("Network error while cancelling your order.");
    } finally {
      setIsCancelling(false);
    }
  }

  if (authStatus === "loading") {
    return (
      <div className="mx-auto max-w-5xl px-4 py-10 sm:px-6">
        <Card className="p-8 text-center">
          <p className="text-sm font-medium text-stone-600">Loading order details...</p>
        </Card>
      </div>
    );
  }

  if (authStatus === "guest" || unauthorized) {
    return (
      <div className="mx-auto max-w-2xl px-4 py-12 sm:px-6">
        <Card className="space-y-4 p-6 sm:p-8">
          <Badge tone="neutral">Customer Account Required</Badge>
          <h1 className="text-2xl font-bold tracking-tight text-stone-900">
            Sign in to view this order
          </h1>
          <p className="text-sm leading-6 text-stone-600">
            Order receipts, Click &amp; Collect pickup codes, and payment verification are protected
            under your customer account.
          </p>
          <div className="flex flex-wrap items-center gap-3 pt-1">
            <Link
              href={`/account?next=/orders/${orderId}`}
              className="inline-flex min-h-11 items-center justify-center rounded-lg bg-brand-600 px-5 py-2.5 text-sm font-semibold text-white shadow-sm hover:bg-brand-700"
            >
              Sign in to View Order
            </Link>
            <Link
              href="/orders"
              className="inline-flex min-h-11 items-center justify-center rounded-lg border border-stone-300 bg-white px-5 py-2.5 text-sm font-semibold text-stone-800 hover:bg-stone-50"
            >
              Back to Orders
            </Link>
          </div>
        </Card>
      </div>
    );
  }

  if (isLoading && !order) {
    return (
      <div className="mx-auto max-w-5xl px-4 py-10 sm:px-6">
        <Card className="p-8 text-center">
          <p className="text-sm font-medium text-stone-600">Loading order details...</p>
        </Card>
      </div>
    );
  }

  if (notFoundError) {
    return (
      <div className="mx-auto max-w-2xl px-4 py-12 sm:px-6">
        <Card className="space-y-4 p-6 sm:p-8">
          <Badge tone="amber">404</Badge>
          <h1 className="text-2xl font-bold tracking-tight text-stone-900">Order not found</h1>
          <p className="text-sm leading-6 text-stone-600">
            We could not find an order matching this link under your account.
          </p>
          <div className="pt-1">
            <Link
              href="/orders"
              className="inline-flex min-h-11 items-center justify-center rounded-lg bg-brand-600 px-5 py-2.5 text-sm font-semibold text-white shadow-sm hover:bg-brand-700"
            >
              Back to Orders
            </Link>
          </div>
        </Card>
      </div>
    );
  }

  if (errorMessage && !order) {
    return (
      <div className="mx-auto max-w-2xl px-4 py-12 sm:px-6">
        <Card className="space-y-4 border-red-200 bg-red-50/70 p-6 sm:p-8">
          <p role="alert" className="text-sm font-semibold text-red-900">
            {errorMessage}
          </p>
          <div className="flex flex-wrap gap-3">
            <Button type="button" variant="secondary" onClick={() => void loadOrder()}>
              Retry
            </Button>
            <Link
              href="/orders"
              className="inline-flex min-h-10 items-center justify-center rounded-lg border border-stone-300 bg-white px-4 py-2 text-sm font-semibold text-stone-800 hover:bg-stone-50"
            >
              Back to Orders
            </Link>
          </div>
        </Card>
      </div>
    );
  }

  if (!order) {
    return null;
  }

  const cancellation = getCancellationState(order, nowMs);
  const hasDiscount = hasPositiveDecimal(order.discount_amount);
  const hasDeposit = hasPositiveDecimal(order.deposit_total);

  return (
    <div className="mx-auto max-w-5xl space-y-6 px-4 py-8 sm:px-6">
      <div className="flex flex-wrap items-start justify-between gap-4 border-b border-stone-200 pb-5">
        <div className="space-y-2">
          <Link
            href="/orders"
            className="inline-flex items-center text-xs font-semibold text-brand-700 hover:text-brand-800"
          >
            ← Back to Orders
          </Link>
          <div className="flex flex-wrap items-center gap-2.5">
            <h1 className="text-2xl font-bold tracking-tight text-stone-900 sm:text-3xl">
              {order.order_number}
            </h1>
            <Badge tone={getOrderStatusTone(order.status)}>
              {formatOrderStatusLabel(order.status)}
            </Badge>
            <Badge tone="neutral">{formatFulfilmentLabel(order.fulfilment_type)}</Badge>
          </div>
          <p className="text-sm text-stone-600">
            Placed {formatOrderDateTime(order.created_at)} · {order.item_count}{" "}
            {order.item_count === 1 ? "item" : "items"}
          </p>
        </div>

        <Button
          type="button"
          variant="secondary"
          disabled={isLoading}
          onClick={() => {
            void loadOrder();
            if (order.status === "PENDING_PAYMENT" && paymentConfigError) {
              void loadPaymentConfig();
            }
            if (
              order.status === "PENDING_PAYMENT" &&
              paymentConfig?.payment_mode === "STRIPE" &&
              paymentSessionError
            ) {
              void loadPaymentSession();
            }
          }}
        >
          {isLoading ? "Refreshing..." : "Refresh Order"}
        </Button>
      </div>

      {errorMessage ? (
        <p
          role="alert"
          className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm font-medium text-red-900"
        >
          {errorMessage}
        </p>
      ) : null}

      {order.status === "PENDING_PAYMENT" ? (
        <div className="space-y-3">
          {paymentConfigError ? (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-950">
              <p role="alert" className="font-medium">
                {paymentConfigError} You can verify payment status below or retry loading payment
                options.
              </p>
              <Button
                type="button"
                variant="secondary"
                disabled={paymentConfigLoading}
                onClick={() => void loadPaymentConfig()}
              >
                {paymentConfigLoading ? "Retrying..." : "Retry Payment Options"}
              </Button>
            </div>
          ) : null}

          {paymentSessionError ? (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-950">
              <p role="alert" className="font-medium">
                {paymentSessionError}
              </p>
              <Button
                type="button"
                variant="secondary"
                onClick={() => void loadPaymentSession()}
              >
                Retry Payment Session
              </Button>
            </div>
          ) : null}

          {paymentConfigLoaded ? (
            <OrderPaymentPanel
              orderId={order.id}
              orderNumber={order.order_number}
              totalAmount={order.total_amount}
              clientSecret={paymentSessionSecret}
              paymentConfig={paymentConfig}
              paymentStatus={order.payment?.status ?? "REQUIRES_PAYMENT"}
              orderStatus={order.status}
              onOrderConverged={(updated) => {
                setOrder(updated);
                setErrorMessage(null);
                setPaymentSessionError(null);
                if (updated.status !== "PENDING_PAYMENT") {
                  setPaymentSessionSecret(null);
                }
              }}
            />
          ) : (
            <Card className="p-5 sm:p-6">
              <p className="text-sm font-medium text-stone-600">
                Checking payment verification options...
              </p>
            </Card>
          )}
        </div>
      ) : null}

      <div className="grid gap-6 lg:grid-cols-3">
        <div className="space-y-6 lg:col-span-2">
          <Card className="space-y-4 p-5 sm:p-6">
            <div className="flex items-center justify-between border-b border-stone-100 pb-3">
              <h2 className="text-lg font-bold text-stone-900">Order Items</h2>
              <span className="text-xs font-medium text-stone-500">
                {order.items.length} {order.items.length === 1 ? "line" : "lines"}
              </span>
            </div>

            <ul className="divide-y divide-stone-100">
              {order.items.map((item) => (
                <li key={item.id} className="space-y-2 py-4 first:pt-0 last:pb-0">
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <p className="text-sm font-bold text-stone-900">
                          {item.product_name_snapshot}
                        </p>
                        <Badge tone={getPickStatusTone(item.pick_status)}>
                          {formatPickStatusLabel(item.pick_status)}
                        </Badge>
                      </div>
                      <p className="text-xs text-stone-500">
                        SKU {item.sku_snapshot} ·{" "}
                        {formatSubstitutionPrefLabel(item.substitution_pref)} · VAT{" "}
                        {formatVatPercent(item.vat_rate)}
                      </p>
                      <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-stone-600">
                        <span>
                          Ordered: {formatOrderQuantity(item.ordered_qty, item.pricing_unit)}
                        </span>
                        {item.picked_qty !== null ? (
                          <span>
                            Picked: {formatOrderQuantity(item.picked_qty, item.pricing_unit)}
                          </span>
                        ) : null}
                        {item.actual_weight_grams !== null ? (
                          <span>Actual weight: {item.actual_weight_grams} g</span>
                        ) : null}
                      </div>
                    </div>

                    <div className="text-right">
                      <p className="text-sm font-bold text-stone-900">
                        {formatEur(item.line_total)}
                      </p>
                      <p className="text-xs text-stone-500">
                        {formatEur(item.unit_price_incl_vat)} each
                      </p>
                      {hasPositiveDecimal(item.deposit_amount) ? (
                        <p className="text-[11px] text-stone-500">
                          +{formatEur(item.deposit_amount)} DRS deposit
                        </p>
                      ) : null}
                      {hasPositiveDecimal(item.discount_allocated) ? (
                        <p className="text-[11px] text-brand-700">
                          -{formatEur(item.discount_allocated)} discount
                        </p>
                      ) : null}
                    </div>
                  </div>

                  {item.substitution ? (
                    <div className="rounded-lg border border-amber-200 bg-amber-50/70 px-3 py-2 text-xs text-amber-950">
                      <p className="font-semibold">
                        Substituted with: {item.substitution.substitute_name_snapshot}
                      </p>
                      <p className="mt-0.5 text-amber-900">
                        Substitute price: {formatEur(item.substitution.substitute_unit_price)}{" "}
                        (original {formatEur(item.substitution.original_unit_price)})
                        {hasPositiveDecimal(item.substitution.refund_delta_eur)
                          ? ` · ${formatEur(item.substitution.refund_delta_eur)} refund due`
                          : " · Store absorbed any price difference"}
                      </p>
                    </div>
                  ) : null}
                </li>
              ))}
            </ul>
          </Card>

          <Card className="space-y-4 p-5 sm:p-6">
            <h2 className="text-lg font-bold text-stone-900">Fulfilment &amp; Slot Details</h2>

            {order.slot ? (
              <div className="rounded-xl border border-stone-200 bg-stone-50 p-4 text-sm">
                <p className="font-semibold text-stone-900">
                  {formatFulfilmentLabel(order.fulfilment_type)} ·{" "}
                  {formatSlotDateHeading(order.slot.slot_date)}
                </p>
                <p className="mt-0.5 text-stone-700">
                  Window: {formatSlotTimeWindow(order.slot.starts_at, order.slot.ends_at)}
                </p>
                <p className="mt-1 text-xs text-stone-500">
                  Amendment &amp; cancellation cutoff:{" "}
                  {formatSlotCutoffTime(order.slot.cutoff_at)}
                </p>
              </div>
            ) : null}

            {order.customer_notes ? (
              <div className="rounded-xl border border-stone-200 bg-white p-3.5 text-xs text-stone-700">
                <span className="font-semibold text-stone-900">Order note: </span>
                <span>{order.customer_notes}</span>
              </div>
            ) : null}

            {order.delivery_fulfilment ? (
              <div className="space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-sm font-bold text-stone-900">Delivery Address &amp; Status</h3>
                  <Badge tone={getFulfilmentSubstatusTone(order.delivery_fulfilment.status)}>
                    {formatFulfilmentSubstatusLabel(order.delivery_fulfilment.status)}
                  </Badge>
                </div>

                <div className="rounded-xl border border-stone-200 bg-white p-4 text-sm text-stone-700">
                  <p className="font-semibold text-stone-900">
                    {order.delivery_fulfilment.recipient_name}
                  </p>
                  <p>{order.delivery_fulfilment.line_1}</p>
                  {order.delivery_fulfilment.line_2 ? (
                    <p>{order.delivery_fulfilment.line_2}</p>
                  ) : null}
                  <p>
                    {order.delivery_fulfilment.city}, {order.delivery_fulfilment.county} ·{" "}
                    {order.delivery_fulfilment.eircode}
                  </p>
                  <p className="mt-1 text-xs text-stone-500">
                    Phone: {order.delivery_fulfilment.phone}
                  </p>
                  {order.delivery_fulfilment.delivery_notes ? (
                    <p className="mt-1 text-xs text-stone-600">
                      Notes: {order.delivery_fulfilment.delivery_notes}
                    </p>
                  ) : null}
                  {order.delivery_fulfilment.driver_name ? (
                    <p className="mt-2 text-xs font-medium text-stone-700">
                      Assigned driver: {order.delivery_fulfilment.driver_name}
                    </p>
                  ) : null}
                </div>

                {order.delivery_fulfilment.attempts &&
                order.delivery_fulfilment.attempts.length > 0 ? (
                  <div className="space-y-2">
                    <h4 className="text-xs font-bold uppercase tracking-wider text-stone-500">
                      Delivery Attempts
                    </h4>
                    <ul className="space-y-2">
                      {order.delivery_fulfilment.attempts.map((attempt) => (
                        <li
                          key={attempt.id}
                          className="rounded-lg border border-stone-200 bg-stone-50 px-3.5 py-2.5 text-xs text-stone-700"
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <span className="font-semibold text-stone-900">
                              Attempt #{attempt.attempt_number} · Driver: {attempt.driver_name}
                            </span>
                            <Badge tone={getFulfilmentSubstatusTone(attempt.outcome)}>
                              {formatFulfilmentSubstatusLabel(attempt.outcome)}
                            </Badge>
                          </div>
                          <p className="mt-1 text-stone-500">
                            Dispatched {formatOrderDateTime(attempt.dispatched_at)}
                            {attempt.completed_at
                              ? ` · Completed ${formatOrderDateTime(attempt.completed_at)}`
                              : ""}
                          </p>
                          {attempt.failure_reason ? (
                            <p className="mt-1 font-medium text-red-800">
                              Reason: {attempt.failure_reason}
                            </p>
                          ) : null}
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}
              </div>
            ) : null}

            {order.collection_fulfilment ? (
              <div className="space-y-3 rounded-xl border border-brand-200 bg-brand-50/40 p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-sm font-bold text-stone-900">Click &amp; Collect Handover</h3>
                  <Badge tone={getFulfilmentSubstatusTone(order.collection_fulfilment.status)}>
                    {formatFulfilmentSubstatusLabel(order.collection_fulfilment.status)}
                  </Badge>
                </div>

                <div>
                  <p className="text-xs uppercase tracking-wider text-stone-500">Pickup Code</p>
                  <p className="font-mono text-2xl font-extrabold tracking-widest text-stone-900">
                    {order.collection_fulfilment.pickup_code}
                  </p>
                </div>

                <div className="flex flex-wrap gap-x-5 gap-y-1 text-xs text-stone-700">
                  {order.collection_fulfilment.staging_zone ? (
                    <span>Staging zone: {order.collection_fulfilment.staging_zone}</span>
                  ) : null}
                  {order.collection_fulfilment.ready_at ? (
                    <span>Ready at: {formatOrderDateTime(order.collection_fulfilment.ready_at)}</span>
                  ) : null}
                  {order.collection_fulfilment.collected_at ? (
                    <span>
                      Collected at: {formatOrderDateTime(order.collection_fulfilment.collected_at)}
                    </span>
                  ) : null}
                </div>
              </div>
            ) : null}
          </Card>

          {order.status_history.length > 0 ? (
            <Card className="space-y-4 p-5 sm:p-6">
              <h2 className="text-lg font-bold text-stone-900">Order Timeline</h2>
              <ol className="space-y-3">
                {order.status_history.map((entry) => (
                  <li
                    key={entry.id}
                    className="flex flex-col gap-1 border-l-2 border-stone-200 pl-3.5 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-bold text-stone-900">
                        {entry.from_status
                          ? `${formatOrderStatusLabel(entry.from_status)} → ${formatOrderStatusLabel(entry.to_status)}`
                          : formatOrderStatusLabel(entry.to_status)}
                      </span>
                      <span className="text-stone-500">
                        {formatOrderDateTime(entry.created_at)}
                      </span>
                    </div>
                    {entry.reason ? <p className="text-stone-600">{entry.reason}</p> : null}
                  </li>
                ))}
              </ol>
            </Card>
          ) : null}
        </div>

        <div className="space-y-6">
          <Card className="space-y-4 p-5 sm:p-6">
            <h2 className="text-lg font-bold text-stone-900">Summary &amp; Payment</h2>

            <dl className="space-y-2 text-sm text-stone-700">
              <div className="flex justify-between">
                <dt>Subtotal (incl. VAT)</dt>
                <dd className="font-semibold text-stone-900">
                  {formatEur(order.subtotal_incl_vat)}
                </dd>
              </div>
              {hasDiscount ? (
                <div className="flex justify-between text-brand-700">
                  <dt>Promo Discount</dt>
                  <dd className="font-semibold">-{formatEur(order.discount_amount)}</dd>
                </div>
              ) : null}
              <div className="flex justify-between">
                <dt>Delivery Fee</dt>
                <dd className="font-semibold text-stone-900">
                  {formatEur(order.delivery_fee_incl_vat)}
                </dd>
              </div>
              {hasDeposit ? (
                <div className="flex justify-between">
                  <dt>Re-turn DRS Deposits</dt>
                  <dd className="font-semibold text-stone-900">{formatEur(order.deposit_total)}</dd>
                </div>
              ) : null}
              <div className="flex justify-between text-xs text-stone-500">
                <dt>VAT Included</dt>
                <dd>{formatEur(order.vat_total)}</dd>
              </div>
              <div className="flex justify-between border-t border-stone-200 pt-2 text-base font-extrabold text-stone-900">
                <dt>Total</dt>
                <dd>{formatEur(order.total_amount)}</dd>
              </div>
            </dl>

            {order.payment ? (
              <div className="space-y-2.5 border-t border-stone-200 pt-4 text-xs">
                <div className="flex items-center justify-between">
                  <span className="font-semibold text-stone-800">Payment</span>
                  <Badge tone={getPaymentStatusTone(order.payment.status)}>
                    {formatPaymentStatusLabel(order.payment.status)}
                  </Badge>
                </div>
                <div className="flex justify-between text-stone-600">
                  <span>Captured</span>
                  <span className="font-semibold text-stone-900">
                    {formatEur(order.payment.amount_captured)}
                  </span>
                </div>
                {hasPositiveDecimal(order.payment.amount_refunded) ? (
                  <div className="flex justify-between text-amber-900">
                    <span>Refunded</span>
                    <span className="font-semibold">
                      {formatEur(order.payment.amount_refunded)}
                    </span>
                  </div>
                ) : null}

                {order.payment.refunds.length > 0 ? (
                  <ul className="space-y-1.5 pt-1">
                    {order.payment.refunds.map((refund) => (
                      <li
                        key={refund.id}
                        className="rounded-lg border border-stone-200 bg-stone-50 p-2.5 text-[11px] text-stone-700"
                      >
                        <div className="flex items-center justify-between font-semibold text-stone-900">
                          <span>Refund {formatEur(refund.amount)}</span>
                          <span>{formatPaymentStatusLabel(refund.status)}</span>
                        </div>
                        <p className="mt-0.5 text-stone-600">{refund.reason}</p>
                      </li>
                    ))}
                  </ul>
                ) : null}
              </div>
            ) : null}
          </Card>

          <Card className="space-y-4 p-5 sm:p-6">
            <h2 className="text-lg font-bold text-stone-900">Order Cancellation</h2>

            {order.status === "CONFIRMED" ? (
              cancellation.canCancel ? (
                <div className="space-y-3">
                  <p className="text-xs leading-5 text-stone-600">
                    You can cancel this order online before{" "}
                    <span className="font-semibold text-stone-900">
                      {cancellation.cutoffFormatted}
                    </span>
                    .
                  </p>

                  {!showCancelForm ? (
                    <Button
                      type="button"
                      variant="secondary"
                      onClick={handleOpenCancelForm}
                    >
                      Cancel Order
                    </Button>
                  ) : (
                    <form onSubmit={(e) => void handleCancelSubmit(e)} className="space-y-3">
                      <Input
                        id="cancel-reason-input"
                        label="Cancellation reason (optional)"
                        maxLength={MAX_CANCEL_REASON_LENGTH}
                        value={cancelReason}
                        disabled={isCancelling}
                        onChange={(e) => setCancelReason(e.target.value)}
                        placeholder="e.g. Delivery window no longer suits"
                      />

                      <div className="flex flex-wrap gap-2">
                        <Button type="submit" variant="primary" disabled={isCancelling}>
                          {isCancelling ? "Cancelling..." : "Confirm Cancellation"}
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          disabled={isCancelling}
                          onClick={() => {
                            setShowCancelForm(false);
                            setCancelError(null);
                          }}
                        >
                          Keep Order
                        </Button>
                      </div>
                    </form>
                  )}
                </div>
              ) : (
                <div className="space-y-3">
                  <p className="text-xs leading-5 text-stone-600">
                    {cancellation.reasonCode === "CUTOFF_PASSED"
                      ? `The cancellation cutoff (${cancellation.cutoffFormatted}) has passed. This order can no longer be cancelled online.`
                      : "Slot cutoff details are unavailable, so this order cannot be cancelled online."}
                  </p>
                  <Button type="button" variant="secondary" disabled>
                    Cancel Order
                  </Button>
                </div>
              )
            ) : order.status === "CANCELLED" ? (
              <p className="text-xs leading-5 text-stone-600">
                This order has been cancelled.
              </p>
            ) : order.status === "PENDING_PAYMENT" ? (
              <p className="text-xs leading-5 text-stone-600">
                This order is awaiting payment authorization. Complete payment verification above or
                allow the reservation hold to expire.
              </p>
            ) : (
              <p className="text-xs leading-5 text-stone-600">
                Orders can only be cancelled while confirmed and before the slot cutoff.
              </p>
            )}

            {cancelError ? (
              <p
                role="alert"
                className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs font-medium text-red-900"
              >
                {cancelError}
              </p>
            ) : null}
          </Card>

          {order.status === "DELIVERED" ||
          order.status === "COLLECTED" ||
          order.status === "PARTIALLY_REFUNDED" ? (
            <OrderReturnsRefundsPanel order={order} />
          ) : null}
        </div>
      </div>
    </div>
  );
}
