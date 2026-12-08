"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { AddressForm } from "@/components/storefront/address-form";
import { useOptionalStorefrontCart } from "@/components/storefront/cart-provider";
import { formatEur } from "@/components/storefront/catalogue-helpers";
import { CheckoutSlotPicker } from "@/components/storefront/checkout-slot-picker";
import { CheckoutSummarySidebar } from "@/components/storefront/checkout-summary-sidebar";
import { OrderPaymentPanel } from "@/components/storefront/order-payment-panel";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import {
  buildCheckoutAttemptFingerprint,
  createCheckoutIdempotencyKey,
  getDefaultSlotDateWindow,
  isSlotSelectable,
} from "@/lib/checkout/helpers";
import type {
  CheckoutConfirmResponse,
  CheckoutPaymentConfigResponse,
  CheckoutPreviewResponse,
  FulfilmentType,
} from "@/lib/checkout/types";
import { cn } from "@/lib/cn";
import type { CreateCustomerAddressRequest, CustomerAddressResponse } from "@/lib/customers/types";
import type { LoyaltyAccountSummaryResponse } from "@/lib/loyalty/types";
import type { OrderDetailResponse, OrderPaymentSessionResponse } from "@/lib/orders/types";
import type { FulfilmentQuoteResponse, PublicSlotListResponse, SlotResponse } from "@/lib/slots/types";

async function readBffError(
  response: Response,
  fallback: string,
): Promise<{ code: string | null; message: string }> {
  try {
    const payload = (await response.json()) as { error?: { code?: string; message?: string } };
    if (payload.error?.message) {
      return {
        code: typeof payload.error.code === "string" ? payload.error.code : null,
        message: payload.error.message,
      };
    }
  } catch {
    // Keep fallback error
  }
  return { code: null, message: fallback };
}

async function readBffErrorMessage(response: Response, fallback: string): Promise<string> {
  const parsed = await readBffError(response, fallback);
  return parsed.message;
}

export function CheckoutWorkspace() {
  const searchParams = useSearchParams();
  const returnOrderId = searchParams.get("order_id");
  const returnRedirectStatus = searchParams.get("redirect_status");

  const cartCtx = useOptionalStorefrontCart();
  const cart = cartCtx?.cart ?? null;
  const authStatus = cartCtx?.authStatus ?? "loading";
  const isAuthenticated = authStatus === "authenticated" && Boolean(cartCtx?.customer?.user);

  const [paymentConfig, setPaymentConfig] = useState<CheckoutPaymentConfigResponse | null>(null);
  const [configError, setConfigError] = useState<string | null>(null);

  const [fulfilmentType, setFulfilmentType] = useState<FulfilmentType>("DELIVERY");
  const [addresses, setAddresses] = useState<CustomerAddressResponse[]>([]);
  const [addressesLoading, setAddressesLoading] = useState(true);
  const [addressError, setAddressError] = useState<string | null>(null);
  const [selectedAddressId, setSelectedAddressId] = useState<string>("");
  const [showNewAddressForm, setShowNewAddressForm] = useState(false);
  const [isSavingAddress, setIsSavingAddress] = useState(false);

  const [slots, setSlots] = useState<SlotResponse[]>([]);
  const [quote, setQuote] = useState<FulfilmentQuoteResponse | null>(null);
  const [slotsLoading, setSlotsLoading] = useState(false);
  const [slotsError, setSlotsError] = useState<string | null>(null);
  const [selectedSlotId, setSelectedSlotId] = useState<string>("");

  const [customerNotes, setCustomerNotes] = useState("");
  const customerNotesRef = useRef(customerNotes);
  customerNotesRef.current = customerNotes;
  const [loyaltyAccount, setLoyaltyAccount] = useState<LoyaltyAccountSummaryResponse | null>(null);
  const [loyaltyPointsToRedeem, setLoyaltyPointsToRedeem] = useState(0);
  const [preview, setPreview] = useState<CheckoutPreviewResponse | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);

  const [isSubmittingConfirm, setIsSubmittingConfirm] = useState(false);
  const [confirmError, setConfirmError] = useState<string | null>(null);
  const [confirmedCheckout, setConfirmedCheckout] = useState<CheckoutConfirmResponse | null>(null);
  const [convergedOrder, setConvergedOrder] = useState<OrderDetailResponse | null>(null);
  const [recoveredClientSecret, setRecoveredClientSecret] = useState<string | null>(null);
  const [redirectPaymentNotice, setRedirectPaymentNotice] = useState<string | null>(null);
  const [redirectSyncLoading, setRedirectSyncLoading] = useState(false);
  const [redirectSyncError, setRedirectSyncError] = useState<string | null>(null);

  const slotsRequestSeqRef = useRef(0);
  const previewRequestSeqRef = useRef(0);
  const confirmAttemptRef = useRef<{ fingerprint: string; key: string } | null>(null);
  const syncedReturnOrderRef = useRef<string | null>(null);

  const selectedAddress =
    addresses.find((address) => address.id === selectedAddressId) ?? null;

  const loadInitialCheckoutData = useCallback(async () => {
    if (!isAuthenticated) {
      return;
    }
    setAddressesLoading(true);
    setAddressError(null);
    setConfigError(null);
    try {
      const [configResp, addrResp, loyaltyResp] = await Promise.all([
        fetch("/api/checkout/config", { method: "GET", cache: "no-store" }),
        fetch("/api/customer/addresses", { method: "GET", cache: "no-store" }),
        fetch("/api/loyalty/account", { method: "GET", cache: "no-store" }).catch(() => null),
      ]);

      if (addrResp.status === 401 || configResp.status === 401 || loyaltyResp?.status === 401) {
        void cartCtx?.markSessionExpired();
        return;
      }

      if (loyaltyResp && loyaltyResp.ok) {
        setLoyaltyAccount((await loyaltyResp.json()) as LoyaltyAccountSummaryResponse);
      }

      if (configResp.ok) {
        setPaymentConfig((await configResp.json()) as CheckoutPaymentConfigResponse);
      } else {
        setConfigError(
          await readBffErrorMessage(configResp, "Unable to load checkout payment configuration."),
        );
      }

      if (addrResp.ok) {
        const list = (await addrResp.json()) as CustomerAddressResponse[];
        setAddresses(list);
        const preferred = list.find((entry) => entry.is_default) ?? list[0];
        setSelectedAddressId(preferred?.id ?? "");
        setShowNewAddressForm(list.length === 0);
      } else {
        setAddressError(
          await readBffErrorMessage(addrResp, "Unable to load saved delivery addresses."),
        );
      }
    } catch {
      setConfigError("Network error while loading checkout settings.");
    } finally {
      setAddressesLoading(false);
    }
  }, [isAuthenticated]);

  useEffect(() => {
    void loadInitialCheckoutData();
  }, [loadInitialCheckoutData]);

  useEffect(() => {
    if (!isAuthenticated || !returnOrderId || syncedReturnOrderRef.current === returnOrderId) {
      return;
    }
    syncedReturnOrderRef.current = returnOrderId;
    setRedirectSyncLoading(true);
    setRedirectSyncError(null);
    setRedirectPaymentNotice(null);
    setRecoveredClientSecret(null);

    void fetch(`/api/orders/${encodeURIComponent(returnOrderId)}/sync-payment`, {
      method: "POST",
    })
      .then(async (resp) => {
        if (resp.status === 401) {
          await cartCtx?.markSessionExpired();
          return;
        }
        if (!resp.ok) {
          setRedirectSyncError(
            await readBffErrorMessage(resp, "Unable to confirm redirected payment status."),
          );
          return;
        }
        const order = (await resp.json()) as OrderDetailResponse;
        if (order.status === "PENDING_PAYMENT") {
          try {
            const sessionResp = await fetch(
              `/api/orders/${encodeURIComponent(returnOrderId)}/payment-session`,
              { method: "GET", cache: "no-store" },
            );
            if (sessionResp.status === 401) {
              await cartCtx?.markSessionExpired();
              return;
            }
            if (sessionResp.ok) {
              const session = (await sessionResp.json()) as OrderPaymentSessionResponse;
              setRecoveredClientSecret(session.client_secret);
              if (
                returnRedirectStatus === "failed" ||
                returnRedirectStatus === "requires_payment_method"
              ) {
                setRedirectPaymentNotice(
                  "Payment authentication did not complete. Please verify your details and try again.",
                );
              }
            } else {
              setRedirectPaymentNotice(
                await readBffErrorMessage(
                  sessionResp,
                  "Unable to reload interactive payment form. Use Verify Payment Status or inspect your order.",
                ),
              );
            }
          } catch {
            setRedirectPaymentNotice(
              "Unable to reload payment session right now. Use Verify Payment Status below.",
            );
          }
        }
        setConvergedOrder(order);
        await cartCtx?.refreshCart();
      })
      .catch(() => {
        setRedirectSyncError("Network error while confirming redirected payment.");
      })
      .finally(() => {
        setRedirectSyncLoading(false);
      });
  }, [cartCtx, isAuthenticated, returnOrderId, returnRedirectStatus]);

  const hasCartItems = Boolean(cart && cart.items.length > 0);
  const cartSubtotalInclVat = cart?.subtotal_incl_vat ?? "";
  const deliveryAddressMissing =
    fulfilmentType === "DELIVERY" && !addressesLoading && !selectedAddress;
  const slotQueryReady =
    isAuthenticated &&
    hasCartItems &&
    (fulfilmentType === "COLLECTION" || (!addressesLoading && Boolean(selectedAddress)));
  const slotQueryEircode = fulfilmentType === "DELIVERY" ? selectedAddress?.eircode ?? "" : "";

  const loadSlotsAndQuote = useCallback(async () => {
    if (!isAuthenticated || !hasCartItems) {
      return;
    }
    if (deliveryAddressMissing) {
      slotsRequestSeqRef.current += 1;
      setSlots([]);
      setQuote(null);
      setSlotsError(null);
      setSlotsLoading(false);
      setSelectedSlotId("");
      return;
    }
    if (!slotQueryReady) {
      return;
    }

    const requestId = ++slotsRequestSeqRef.current;
    setSlotsLoading(true);
    setSlotsError(null);

    try {
      const { from, to } = getDefaultSlotDateWindow();
      const params = new URLSearchParams({
        type: fulfilmentType,
        from,
        to,
        merchandise_subtotal_incl_vat: cartSubtotalInclVat,
      });
      if (fulfilmentType === "DELIVERY" && slotQueryEircode) {
        params.set("eircode", slotQueryEircode);
      }

      const resp = await fetch(`/api/slots?${params.toString()}`, {
        method: "GET",
        cache: "no-store",
      });
      if (requestId !== slotsRequestSeqRef.current) {
        return;
      }
      if (resp.status === 401) {
        void cartCtx?.markSessionExpired();
        return;
      }
      if (!resp.ok) {
        const errorMsg = await readBffErrorMessage(
          resp,
          "Unable to load time slots right now.",
        );
        if (requestId !== slotsRequestSeqRef.current) {
          return;
        }
        setSlotsError(errorMsg);
        setSlots([]);
        setQuote(null);
        setSelectedSlotId("");
        return;
      }

      const data = (await resp.json()) as PublicSlotListResponse;
      if (requestId !== slotsRequestSeqRef.current) {
        return;
      }
      setSlots(data.items);
      setQuote(data.quote ?? null);
      setSelectedSlotId((currentId) => {
        const stillValid = data.items.some(
          (slot) => slot.id === currentId && slot.slot_type === fulfilmentType && isSlotSelectable(slot),
        );
        return stillValid ? currentId : "";
      });
    } catch {
      if (requestId === slotsRequestSeqRef.current) {
        setSlotsError("Network error while loading delivery slots.");
        setSlots([]);
        setQuote(null);
        setSelectedSlotId("");
      }
    } finally {
      if (requestId === slotsRequestSeqRef.current) {
        setSlotsLoading(false);
      }
    }
  }, [
    cartSubtotalInclVat,
    deliveryAddressMissing,
    fulfilmentType,
    hasCartItems,
    isAuthenticated,
    slotQueryEircode,
    slotQueryReady,
  ]);

  useEffect(() => {
    void loadSlotsAndQuote();
    return () => {
      slotsRequestSeqRef.current += 1;
    };
  }, [loadSlotsAndQuote]);

  const canFetchPreview = Boolean(
    isAuthenticated &&
      cart &&
      cart.items.length > 0 &&
      selectedSlotId &&
      (fulfilmentType === "COLLECTION" ||
        (selectedAddressId && !slotsLoading && quote?.serviceable !== false)),
  );

  const loadAuthoritativePreview = useCallback(async () => {
    if (!canFetchPreview || !cart) {
      previewRequestSeqRef.current += 1;
      setPreview(null);
      setPreviewError(null);
      setPreviewLoading(false);
      return;
    }

    const requestId = ++previewRequestSeqRef.current;
    setPreviewLoading(true);
    setPreviewError(null);

    try {
      const resp = await fetch("/api/checkout/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          fulfilment_type: fulfilmentType,
          slot_id: selectedSlotId,
          ...(fulfilmentType === "DELIVERY" ? { address_id: selectedAddressId } : {}),
          ...(cart.promo_code ? { promo_code: cart.promo_code } : {}),
          ...(loyaltyPointsToRedeem > 0 ? { loyalty_points_to_redeem: loyaltyPointsToRedeem } : {}),
          ...(customerNotesRef.current.trim()
            ? { customer_notes: customerNotesRef.current.trim() }
            : {}),
        }),
      });
      if (requestId !== previewRequestSeqRef.current) {
        return;
      }
      if (resp.status === 401) {
        void cartCtx?.markSessionExpired();
        return;
      }
      if (!resp.ok) {
        const parsedError = await readBffError(
          resp,
          "Unable to verify checkout totals right now.",
        );
        if (requestId !== previewRequestSeqRef.current) {
          return;
        }
        setPreview(null);
        setPreviewError(parsedError.message);
        if (parsedError.code === "SLOT_FULL" || parsedError.code === "SLOT_CUTOFF_PASSED") {
          void loadSlotsAndQuote();
        }
        return;
      }
      const nextPreview = (await resp.json()) as CheckoutPreviewResponse;
      if (requestId !== previewRequestSeqRef.current) {
        return;
      }
      setPreview(nextPreview);
    } catch {
      if (requestId === previewRequestSeqRef.current) {
        setPreview(null);
        setPreviewError("Network error while verifying checkout totals.");
      }
    } finally {
      if (requestId === previewRequestSeqRef.current) {
        setPreviewLoading(false);
      }
    }
  }, [
    canFetchPreview,
    cart,
    fulfilmentType,
    loadSlotsAndQuote,
    loyaltyPointsToRedeem,
    selectedAddressId,
    selectedSlotId,
  ]);

  useEffect(() => {
    void loadAuthoritativePreview();
    return () => {
      previewRequestSeqRef.current += 1;
    };
  }, [loadAuthoritativePreview]);

  async function handleAddInlineAddress(
    payload: CreateCustomerAddressRequest,
  ): Promise<{ ok: boolean; error?: string }> {
    setIsSavingAddress(true);
    setAddressError(null);
    try {
      const resp = await fetch("/api/customer/addresses", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (resp.status === 401) {
        await cartCtx?.markSessionExpired();
        return { ok: false, error: "Your session has expired. Please sign in again." };
      }
      if (!resp.ok) {
        return {
          ok: false,
          error: await readBffErrorMessage(resp, "Unable to save delivery address."),
        };
      }
      const created = (await resp.json()) as CustomerAddressResponse;
      setAddresses((prev) => {
        const normalizedPrev = created.is_default
          ? prev.map((entry) => ({ ...entry, is_default: false }))
          : prev;
        return [...normalizedPrev, created];
      });
      setSelectedAddressId(created.id);
      setShowNewAddressForm(false);
      return { ok: true };
    } catch {
      return { ok: false, error: "Network error while saving delivery address." };
    } finally {
      setIsSavingAddress(false);
    }
  }

  function handleSelectFulfilmentType(nextType: FulfilmentType) {
    if (nextType === fulfilmentType) {
      return;
    }
    previewRequestSeqRef.current += 1;
    setFulfilmentType(nextType);
    setSelectedSlotId("");
    setPreview(null);
    setPreviewError(null);
    setPreviewLoading(false);
    setConfirmError(null);
  }

  async function handleConfirmOrder() {
    if (!cart || !selectedSlotId) {
      return;
    }

    const fingerprint = buildCheckoutAttemptFingerprint({
      cartUpdatedAt: cart.updated_at,
      subtotalInclVat: cart.subtotal_incl_vat,
      fulfilmentType,
      slotId: selectedSlotId,
      addressId: selectedAddressId || null,
      promoCode: cart.promo_code ?? null,
      loyaltyPointsToRedeem,
      customerNotes,
    });

    if (confirmAttemptRef.current?.fingerprint !== fingerprint) {
      confirmAttemptRef.current = {
        fingerprint,
        key: createCheckoutIdempotencyKey(),
      };
    }

    setIsSubmittingConfirm(true);
    setConfirmError(null);

    try {
      const resp = await fetch("/api/checkout/confirm", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Idempotency-Key": confirmAttemptRef.current.key,
        },
        body: JSON.stringify({
          fulfilment_type: fulfilmentType,
          slot_id: selectedSlotId,
          ...(fulfilmentType === "DELIVERY" ? { address_id: selectedAddressId } : {}),
          ...(cart.promo_code ? { promo_code: cart.promo_code } : {}),
          ...(loyaltyPointsToRedeem > 0 ? { loyalty_points_to_redeem: loyaltyPointsToRedeem } : {}),
          ...(customerNotes.trim() ? { customer_notes: customerNotes.trim() } : {}),
        }),
      });

      if (resp.status === 401) {
        await cartCtx?.markSessionExpired();
        return;
      }
      if (!resp.ok) {
        const parsedError = await readBffError(resp, "Unable to place order right now.");
        setConfirmError(parsedError.message);
        if (parsedError.code === "PAYMENT_REJECTED") {
          confirmAttemptRef.current = null;
          await cartCtx?.refreshCart();
        }
        return;
      }

      const confirmed = (await resp.json()) as CheckoutConfirmResponse;
      setConfirmedCheckout(confirmed);
      confirmAttemptRef.current = null;
      await cartCtx?.refreshCart();
    } catch {
      setConfirmError("Network error while placing order. Your attempt key is preserved for retry.");
    } finally {
      setIsSubmittingConfirm(false);
    }
  }

  if (!cartCtx || authStatus === "loading" || (cartCtx.isLoading && !cart)) {
    return (
      <div className="mx-auto max-w-5xl px-4 py-10 sm:px-6">
        <Card className="p-8 text-center">
          <p className="text-sm font-medium text-stone-600">Preparing your checkout...</p>
        </Card>
      </div>
    );
  }

  if (!isAuthenticated) {
    return (
      <div className="mx-auto max-w-xl px-4 py-10 sm:px-6">
        <Card className="space-y-4 p-6 text-center sm:p-8">
          <Badge tone="brand">Checkout</Badge>
          <h1 className="text-2xl font-bold text-stone-900">Sign in to complete your order</h1>
          <p className="text-sm text-stone-600">
            Sign in or create an account to choose your delivery address or collection slot and pay
            securely. Your browser cart will sync automatically.
          </p>
          <div className="pt-2">
            <Link
              href="/account?next=/checkout"
              className="inline-flex min-h-11 items-center justify-center rounded-lg bg-brand-600 px-5 py-2.5 text-sm font-semibold text-white shadow-sm hover:bg-brand-700"
            >
              Sign in to Continue Checkout
            </Link>
          </div>
        </Card>
      </div>
    );
  }

  if (redirectSyncLoading) {
    return (
      <div className="mx-auto max-w-xl px-4 py-10 sm:px-6">
        <Card className="p-8 text-center">
          <p className="text-sm font-medium text-stone-600">
            Verifying your returned payment status...
          </p>
        </Card>
      </div>
    );
  }

  if (redirectSyncError) {
    return (
      <div className="mx-auto max-w-xl px-4 py-10 sm:px-6">
        <Card className="space-y-4 p-6 sm:p-8">
          <Badge tone="amber">Payment Verification Needed</Badge>
          <h1 className="text-2xl font-bold text-stone-900">Unable to verify payment</h1>
          <p className="text-sm text-red-700">{redirectSyncError}</p>
          <div className="flex flex-wrap gap-3">
            <Link
              href={returnOrderId ? `/orders/${returnOrderId}` : "/orders"}
              className="inline-flex min-h-11 items-center justify-center rounded-lg bg-brand-600 px-5 py-2.5 text-sm font-semibold text-white hover:bg-brand-700"
            >
              Open Order Status
            </Link>
          </div>
        </Card>
      </div>
    );
  }

  if (convergedOrder) {
    const pickupCode = convergedOrder.collection_fulfilment?.pickup_code;
    const isConfirmed = convergedOrder.status === "CONFIRMED";
    const isCancelled = convergedOrder.status === "CANCELLED";

    return (
      <div className="mx-auto max-w-2xl space-y-6 px-4 py-10 sm:px-6">
        <Card className="space-y-5 p-6 sm:p-8">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <Badge tone={isConfirmed ? "brand" : isCancelled ? "neutral" : "amber"}>
                {convergedOrder.status}
              </Badge>
              <h1 className="mt-2.5 text-2xl font-bold text-stone-900">
                {isConfirmed
                  ? "Order Confirmed"
                  : isCancelled
                    ? "Order Cancelled"
                    : "Order Updated"}
              </h1>
              <p className="mt-1 text-sm text-stone-600">
                Order reference:{" "}
                <span className="font-bold text-stone-900">{convergedOrder.order_number}</span>
              </p>
            </div>
            <div className="text-right">
              <p className="text-xs text-stone-500">Total</p>
              <p className="text-xl font-bold text-stone-900">
                {formatEur(convergedOrder.total_amount)}
              </p>
            </div>
          </div>

          {pickupCode && isConfirmed ? (
            <div className="rounded-xl border border-brand-600/20 bg-brand-50 p-4">
              <p className="text-xs font-semibold uppercase tracking-wide text-brand-900">
                Click &amp; Collect Pickup Code
              </p>
              <p className="mt-1 text-2xl font-bold tracking-wider text-brand-900">{pickupCode}</p>
            </div>
          ) : null}

          {convergedOrder.status === "PENDING_PAYMENT" ? (
            <div className="space-y-3">
              {redirectPaymentNotice ? (
                <p
                  role="alert"
                  className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs font-medium text-amber-950"
                >
                  {redirectPaymentNotice}
                </p>
              ) : null}
              <OrderPaymentPanel
                orderId={convergedOrder.id}
                orderNumber={convergedOrder.order_number}
                totalAmount={convergedOrder.total_amount}
                clientSecret={confirmedCheckout?.client_secret ?? recoveredClientSecret ?? null}
                paymentConfig={paymentConfig}
                paymentStatus={convergedOrder.payment?.status ?? "REQUIRES_PAYMENT"}
                orderStatus={convergedOrder.status}
                onOrderConverged={(updated) => {
                  setConvergedOrder(updated);
                  setRedirectPaymentNotice(null);
                  if (updated.status !== "PENDING_PAYMENT") {
                    setRecoveredClientSecret(null);
                  }
                }}
              />
            </div>
          ) : null}

          <div className="flex flex-wrap gap-3 border-t border-stone-100 pt-4">
            <Link
              href={`/orders/${convergedOrder.id}`}
              className="inline-flex min-h-11 items-center justify-center rounded-lg bg-brand-600 px-5 py-2.5 text-sm font-semibold text-white hover:bg-brand-700"
            >
              View Order Details
            </Link>
            <Link
              href="/catalogue"
              className="inline-flex min-h-11 items-center justify-center rounded-lg border border-stone-300 bg-white px-5 py-2.5 text-sm font-semibold text-stone-900 hover:bg-stone-50"
            >
              Continue Shopping
            </Link>
          </div>
        </Card>
      </div>
    );
  }

  if (confirmedCheckout) {
    return (
      <div className="mx-auto max-w-2xl space-y-6 px-4 py-10 sm:px-6">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <Badge tone="brand">Order Created</Badge>
            <h1 className="mt-2 text-2xl font-bold text-stone-900">
              {confirmedCheckout.order_number}
            </h1>
            <p className="mt-1 text-xs text-stone-600">
              Your slot and stock holds are reserved while you complete payment.
            </p>
          </div>
          <Link
            href={`/orders/${confirmedCheckout.order_id}`}
            className="inline-flex min-h-10 items-center justify-center rounded-lg border border-stone-300 bg-white px-4 py-2 text-xs font-semibold text-stone-900 hover:bg-stone-50"
          >
            View Order Details
          </Link>
        </div>

        <OrderPaymentPanel
          orderId={confirmedCheckout.order_id}
          orderNumber={confirmedCheckout.order_number}
          totalAmount={confirmedCheckout.total_amount}
          clientSecret={confirmedCheckout.client_secret}
          paymentConfig={paymentConfig}
          paymentStatus={confirmedCheckout.payment_status}
          orderStatus={confirmedCheckout.status}
          reservationExpiresAt={confirmedCheckout.reservation_expires_at}
          onOrderConverged={setConvergedOrder}
        />
      </div>
    );
  }

  const hasCartBlockers = Boolean(
    !cart ||
      cart.items.length === 0 ||
      cart.has_warnings ||
      cartCtx.pendingGuestCount > 0 ||
      cartCtx.pendingMergeError,
  );

  if (hasCartBlockers || !cart) {
    return (
      <div className="mx-auto max-w-xl px-4 py-10 sm:px-6">
        <Card className="space-y-4 p-6 text-center sm:p-8">
          <Badge tone="amber">Cart Review Needed</Badge>
          <h1 className="text-2xl font-bold text-stone-900">
            {!cart || cart.items.length === 0
              ? "Your shopping cart is empty"
              : "Review your cart before checkout"}
          </h1>
          <p className="text-sm text-stone-600">
            {!cart || cart.items.length === 0
              ? "Add groceries to your basket before choosing a delivery or collection slot."
              : "Please review item price updates, stock notices, or pending cart sync items in your cart."}
          </p>
          {confirmError ? (
            <p
              role="alert"
              className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs font-medium text-red-800"
            >
              {confirmError}
            </p>
          ) : null}
          <div className="flex flex-wrap justify-center gap-3 pt-2">
            <Link
              href="/cart"
              className="inline-flex min-h-11 items-center justify-center rounded-lg bg-brand-600 px-5 py-2.5 text-sm font-semibold text-white hover:bg-brand-700"
            >
              Review Cart Before Checkout
            </Link>
            <Link
              href="/catalogue"
              className="inline-flex min-h-11 items-center justify-center rounded-lg border border-stone-300 bg-white px-5 py-2.5 text-sm font-semibold text-stone-900 hover:bg-stone-50"
            >
              Browse Catalogue
            </Link>
          </div>
        </Card>
      </div>
    );
  }

  const isServiceable =
    fulfilmentType === "COLLECTION" || (!slotsError && (quote?.serviceable ?? true));
  const hasRequiredAddress = fulfilmentType === "COLLECTION" || Boolean(selectedAddressId);
  const hasCurrentPreview = Boolean(
    preview &&
      preview.fulfilment_type === fulfilmentType &&
      preview.slot_id === selectedSlotId &&
      (fulfilmentType === "COLLECTION" || preview.address_id === selectedAddressId),
  );
  const canConfirmOrder = Boolean(
    selectedSlotId &&
      hasRequiredAddress &&
      !slotsLoading &&
      hasCurrentPreview &&
      preview?.meets_min_order &&
      preview?.tax_config_confirmed &&
      !previewLoading &&
      !previewError &&
      isServiceable &&
      paymentConfig &&
      paymentConfig.payment_mode !== "UNCONFIGURED",
  );

  return (
    <div className="mx-auto max-w-6xl space-y-6 px-4 py-8 sm:px-6 sm:py-10">
      <div className="flex flex-wrap items-end justify-between gap-4 border-b border-stone-200 pb-6">
        <div>
          <Badge tone="brand">Checkout</Badge>
          <h1 className="mt-2.5 text-3xl font-bold tracking-tight text-stone-900">
            Delivery, Slot &amp; Order Review
          </h1>
          <p className="mt-1 text-sm text-stone-600">
            Choose home delivery or store collection, reserve your slot, and verify live Irish
            VAT and Re-turn DRS totals.
          </p>
        </div>

        <Link
          href="/cart"
          className="inline-flex min-h-10 items-center justify-center rounded-lg border border-stone-300 bg-white px-4 py-2 text-xs font-semibold text-stone-900 hover:bg-stone-50"
        >
          Back to Cart
        </Link>
      </div>

      {configError ? (
        <div
          role="alert"
          className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-xs font-medium text-red-800"
        >
          {configError}
        </div>
      ) : null}

      <div className="grid gap-8 lg:grid-cols-[1fr_360px] lg:items-start">
        <div className="space-y-6">
          {/* 1. Fulfilment type */}
          <Card className="space-y-4 p-5 sm:p-6">
            <div>
              <h2 className="text-lg font-bold text-stone-900">1. Fulfilment Method</h2>
              <p className="mt-0.5 text-xs text-stone-600">
                Home delivery checks your Eircode catchment; store collection provides a pickup code
                when packed.
              </p>
            </div>

            <div
              role="radiogroup"
              aria-label="Fulfilment method"
              className="grid gap-3 sm:grid-cols-2"
            >
              <button
                type="button"
                role="radio"
                aria-checked={fulfilmentType === "DELIVERY"}
                onClick={() => handleSelectFulfilmentType("DELIVERY")}
                className={cn(
                  "rounded-xl border p-4 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600",
                  fulfilmentType === "DELIVERY"
                    ? "border-brand-600 bg-brand-50/70 ring-1 ring-brand-600"
                    : "border-stone-200 bg-white hover:bg-stone-50",
                )}
              >
                <span className="block text-sm font-bold text-stone-900">Home Delivery</span>
                <span className="mt-1 block text-xs text-stone-600">
                  Delivered to your saved Eircode within your chosen 2-hour window.
                </span>
              </button>

              <button
                type="button"
                role="radio"
                aria-checked={fulfilmentType === "COLLECTION"}
                onClick={() => handleSelectFulfilmentType("COLLECTION")}
                className={cn(
                  "rounded-xl border p-4 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600",
                  fulfilmentType === "COLLECTION"
                    ? "border-brand-600 bg-brand-50/70 ring-1 ring-brand-600"
                    : "border-stone-200 bg-white hover:bg-stone-50",
                )}
              >
                <span className="block text-sm font-bold text-stone-900">Store Collection</span>
                <span className="mt-1 block text-xs text-stone-600">
                  Click &amp; Collect in-store with an instant pickup verification code.
                </span>
              </button>
            </div>
          </Card>

          {/* 2. Delivery Address & Serviceability */}
          {fulfilmentType === "DELIVERY" ? (
            <Card className="space-y-4 p-5 sm:p-6">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h2 className="text-lg font-bold text-stone-900">2. Delivery Address</h2>
                  <p className="mt-0.5 text-xs text-stone-600">
                    Select a saved Irish address or add a new delivery location.
                  </p>
                </div>
                {!addressesLoading && addresses.length > 0 ? (
                  <Button
                    type="button"
                    variant="secondary"
                    onClick={() => setShowNewAddressForm((prev) => !prev)}
                    className="min-h-9 px-3 py-1.5 text-xs"
                  >
                    {showNewAddressForm ? "Hide Address Form" : "+ Add New Address"}
                  </Button>
                ) : null}
              </div>

              {addressError ? (
                <p
                  role="alert"
                  className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs font-medium text-red-800"
                >
                  {addressError}
                </p>
              ) : null}

              {addressesLoading ? (
                <p className="text-xs text-stone-500">Loading your saved addresses...</p>
              ) : (
                <>
                  {addresses.length > 0 ? (
                    <div
                      role="radiogroup"
                      aria-label="Delivery address"
                      className="grid gap-3 sm:grid-cols-2"
                    >
                      {addresses.map((address) => {
                        const selected = selectedAddressId === address.id;
                        return (
                          <button
                            key={address.id}
                            type="button"
                            role="radio"
                            aria-checked={selected}
                            onClick={() => setSelectedAddressId(address.id)}
                            className={cn(
                              "flex flex-col items-start gap-1 rounded-xl border p-3.5 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600",
                              selected
                                ? "border-brand-600 bg-brand-50/70 ring-1 ring-brand-600"
                                : "border-stone-200 bg-white hover:bg-stone-50",
                            )}
                          >
                            <div className="flex w-full items-center justify-between gap-2">
                              <span className="text-sm font-bold text-stone-900">
                                {address.label}
                              </span>
                              <div className="flex items-center gap-1.5">
                                {address.is_default ? <Badge tone="brand">Default</Badge> : null}
                                <Badge tone="neutral">{address.eircode}</Badge>
                              </div>
                            </div>
                            <span className="text-xs text-stone-700">{address.line_1}</span>
                            {address.line_2 ? (
                              <span className="text-xs text-stone-600">{address.line_2}</span>
                            ) : null}
                            <span className="text-xs text-stone-600">
                              {address.city}, Co. {address.county}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  ) : null}

                  {showNewAddressForm ? (
                    <div className="rounded-xl border border-stone-200 bg-stone-50/70 p-4">
                      <h3 className="mb-3 text-sm font-bold text-stone-900">
                        New Delivery Address
                      </h3>
                      <AddressForm
                        idPrefix="checkout-addr"
                        submitLabel="Use This Address"
                        isSubmitting={isSavingAddress}
                        defaultIsDefault={addresses.length === 0}
                        onSubmitAddress={handleAddInlineAddress}
                        onCancel={
                          addresses.length > 0 ? () => setShowNewAddressForm(false) : undefined
                        }
                      />
                    </div>
                  ) : null}
                </>
              )}

              {quote ? (
                quote.serviceable ? (
                  <div
                    role="status"
                    className="rounded-xl border border-brand-600/20 bg-brand-50 px-3.5 py-2.5 text-xs text-brand-950"
                  >
                    Delivery available for{" "}
                    <span className="font-bold">
                      {quote.normalized_eircode ?? selectedAddress?.eircode}
                    </span>
                    {" · "}
                    Fee {formatEur(quote.fee_incl_vat)}
                    {quote.free_delivery_threshold_eur
                      ? ` (Free delivery over ${formatEur(quote.free_delivery_threshold_eur)})`
                      : ""}
                    . Minimum order {formatEur(quote.min_order_eur)}.
                  </div>
                ) : (
                  <div
                    role="alert"
                    className="rounded-xl border border-red-200 bg-red-50 px-3.5 py-2.5 text-xs font-medium text-red-900"
                  >
                    {quote.message ??
                      "This Eircode is currently outside our delivery zone. Choose another address or switch to Store Collection."}
                  </div>
                )
              ) : null}
            </Card>
          ) : null}

          {/* 3. Fulfilment Slot Picker */}
          <Card className="space-y-4 p-5 sm:p-6">
            <div>
              <h2 className="text-lg font-bold text-stone-900">
                {fulfilmentType === "DELIVERY" ? "3. Delivery Slot" : "2. Collection Slot"}
              </h2>
              <p className="mt-0.5 text-xs text-stone-600">
                Times are shown in local store time (Europe/Dublin).
              </p>
            </div>

            {fulfilmentType === "DELIVERY" && !addressesLoading && !selectedAddress ? (
              <p className="rounded-xl border border-stone-200 bg-stone-50 px-4 py-4 text-xs text-stone-600">
                Save or select a delivery address above to check delivery slots and fee quotes.
              </p>
            ) : (
              <CheckoutSlotPicker
                fulfilmentType={fulfilmentType}
                slots={slots}
                isLoading={slotsLoading}
                errorMessage={slotsError}
                selectedSlotId={selectedSlotId}
                onSelectSlot={setSelectedSlotId}
                onRetry={() => void loadSlotsAndQuote()}
              />
            )}
          </Card>

          {/* 4. Order Notes & Itemized Quote */}
          <Card className="space-y-4 p-5 sm:p-6">
            <div>
              <label
                htmlFor="checkout-customer-notes"
                className="block text-sm font-bold text-stone-900"
              >
                Order Notes for Picker / Driver (optional)
              </label>
              <textarea
                id="checkout-customer-notes"
                rows={2}
                maxLength={500}
                value={customerNotes}
                onChange={(event) => setCustomerNotes(event.target.value)}
                placeholder="Bananas slightly green, leave chilled bag by side gate..."
                className="mt-1.5 w-full rounded-lg border border-stone-300 bg-white p-3 text-sm text-stone-900 placeholder:text-stone-400 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              />
            </div>

            {preview && preview.items.length > 0 ? (
              <div className="space-y-2 border-t border-stone-100 pt-4">
                <h3 className="text-xs font-bold uppercase tracking-wide text-stone-600">
                  Authoritative Item Breakdown
                </h3>
                <ul className="divide-y divide-stone-100 text-xs">
                  {preview.items.map((item) => (
                    <li
                      key={item.product_id}
                      className="flex flex-wrap items-center justify-between gap-2 py-2"
                    >
                      <div>
                        <p className="font-semibold text-stone-900">{item.name}</p>
                        <p className="text-stone-500">
                          {item.ordered_qty} × {formatEur(item.unit_price_incl_vat)} (
                          {item.unit_display_label})
                          {Number(item.deposit_amount) > 0
                            ? ` + ${formatEur(item.deposit_amount)} DRS`
                            : ""}
                        </p>
                      </div>
                      <span className="font-bold text-stone-900">
                        {formatEur(item.line_total)}
                      </span>
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
          </Card>
        </div>

        <CheckoutSummarySidebar
          cart={cart}
          fulfilmentType={fulfilmentType}
          preview={preview}
          previewLoading={previewLoading}
          previewError={previewError}
          paymentConfig={paymentConfig}
          isMutatingCart={cartCtx.isMutating}
          isSubmittingConfirm={isSubmittingConfirm}
          confirmError={confirmError}
          canConfirm={canConfirmOrder}
          onApplyPromo={cartCtx.applyPromo}
          onRemovePromo={cartCtx.removePromo}
          onConfirmOrder={() => void handleConfirmOrder()}
          loyaltyAccount={loyaltyAccount}
          loyaltyPointsToRedeem={loyaltyPointsToRedeem}
          onApplyLoyaltyPoints={(points) => {
            setConfirmError(null);
            setLoyaltyPointsToRedeem(points);
          }}
          onClearLoyaltyPoints={() => {
            setConfirmError(null);
            setLoyaltyPointsToRedeem(0);
          }}
        />
      </div>
    </div>
  );
}
