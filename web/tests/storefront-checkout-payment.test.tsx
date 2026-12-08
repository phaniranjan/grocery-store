import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

const mockRouter = {
  push: vi.fn(),
  replace: vi.fn(),
  refresh: vi.fn(),
  back: vi.fn(),
  forward: vi.fn(),
  prefetch: vi.fn(),
};
let currentSearchParams = new URLSearchParams("");

vi.mock("next/navigation", () => ({
  useRouter: () => mockRouter,
  useSearchParams: () => currentSearchParams,
}));

import { StorefrontCartProvider } from "@/components/storefront/cart-provider";
import { CheckoutWorkspace } from "@/components/storefront/checkout-workspace";
import { clearGuestCartEntries } from "@/lib/cart/guest-cart";
import type { CartResponse } from "@/lib/cart/types";
import type { CheckoutConfirmResponse, CheckoutPreviewResponse } from "@/lib/checkout/types";
import type { CustomerProfileResponse } from "@/lib/customers/types";
import type { OrderDetailResponse } from "@/lib/orders/types";
import type { PublicSlotListResponse } from "@/lib/slots/types";

const WATER_ID = "44444444-4444-4444-8444-444444444444";
const CUSTOMER_ID = "88888888-8888-4888-8888-888888888888";
const PROFILE_ID = "77777777-7777-4777-8777-777777777777";
const SLOT_ID = "bbbb1111-1111-4111-8111-111111111111";
const ORDER_ID = "55555555-5555-4555-8555-555555555555";

const PROFILE: CustomerProfileResponse = {
  id: PROFILE_ID,
  user_id: CUSTOMER_ID,
  email: "aoife@example.ie",
  first_name: "Aoife",
  last_name: "Byrne",
  phone: "+353871234567",
  default_substitution_pref: "ALLOW_SIMILAR",
  marketing_opt_in: false,
  anonymized_at: null,
  created_at: "2026-12-01T10:00:00Z",
  updated_at: "2026-12-01T10:00:00Z",
};

const ACTIVE_CART: CartResponse = {
  id: "99999999-9999-4999-8999-999999999999",
  customer_id: CUSTOMER_ID,
  promo_code: null,
  promo_warning: null,
  promo_warning_code: null,
  items: [
    {
      id: WATER_ID,
      product_id: WATER_ID,
      sku: "DRK-SPK-002",
      name: "Sparkling Ballygowan Water",
      slug: "sparkling-ballygowan-water",
      brand: "Ballygowan",
      image_url: null,
      pricing_unit: "UNIT",
      unit_display_label: "500 ml bottle",
      quantity: "4.000",
      substitution_pref: "ALLOW_SIMILAR",
      is_active: true,
      available_qty: "12.000",
      in_stock: true,
      low_stock: false,
      unit_price_incl_vat: "6.00",
      deposit_amount_eur: "0.15",
      tax_category: {
        id: "66666666-6666-4666-8666-666666666666",
        code: "STANDARD_23",
        name: "Standard VAT",
        rate: "0.2300",
      },
      unit_price_snapshot_eur: "6.00",
      deposit_snapshot_eur: "0.15",
      tax_rate_snapshot: "0.2300",
      price_changed: false,
      deposit_changed: false,
      tax_rate_changed: false,
      unit_price_delta_eur: "0.00",
      insufficient_stock: false,
      warnings: [],
      line_subtotal_incl_vat: "24.00",
      discount_allocated: "0.00",
      line_deposit_total: "0.60",
      line_vat_amount: "4.49",
      line_total_incl_vat: "24.60",
    },
  ],
  item_count: 1,
  availability_advisory: true,
  has_warnings: false,
  has_price_changes: false,
  has_stock_issues: false,
  subtotal_incl_vat: "24.00",
  discount_amount: "0.00",
  deposit_total: "0.60",
  vat_total: "4.49",
  vat_buckets: [
    {
      vat_rate: "0.2300",
      merchandise_gross_incl_vat: "24.00",
      merchandise_net_excl_vat: "19.51",
      merchandise_vat_amount: "4.49",
    },
  ],
  estimated_total_incl_vat: "24.60",
  tax_config_confirmed: true,
  updated_at: "2026-12-05T08:00:00Z",
};

const EMPTY_CART: CartResponse = {
  ...ACTIVE_CART,
  items: [],
  item_count: 0,
  subtotal_incl_vat: "0.00",
  deposit_total: "0.00",
  vat_total: "0.00",
  vat_buckets: [],
  estimated_total_incl_vat: "0.00",
};

const COLLECTION_SLOTS: PublicSlotListResponse = {
  items: [
    {
      id: SLOT_ID,
      slot_type: "COLLECTION",
      slot_date: "2026-12-06",
      starts_at: "2026-12-06T15:00:00Z",
      ends_at: "2026-12-06T16:00:00Z",
      cutoff_at: "2026-12-06T13:00:00Z",
      max_orders: 8,
      reserved_count: 1,
      remaining_capacity: 7,
      is_blocked: false,
      is_open: true,
    },
  ],
  total: 1,
  quote: {
    slot_type: "COLLECTION",
    serviceable: true,
    reason_code: null,
    message: null,
    normalized_eircode: null,
    matched_prefix: null,
    fee_incl_vat: "0.00",
    free_delivery_applied: false,
    free_delivery_threshold_eur: null,
    min_order_eur: "10.00",
    merchandise_subtotal_incl_vat: "24.00",
    meets_min_order: true,
  },
};

const COLLECTION_PREVIEW: CheckoutPreviewResponse = {
  fulfilment_type: "COLLECTION",
  slot_id: SLOT_ID,
  address_id: null,
  normalized_eircode: null,
  promo_code: null,
  items: [],
  vat_buckets: [],
  subtotal_incl_vat: "24.00",
  discount_amount: "0.00",
  loyalty_points_to_redeem: 0,
  loyalty_discount_amount: "0.00",
  loyalty_available_points: 0,
  loyalty_max_redeemable_points: 0,
  estimated_points_earned: 0,
  loyalty_program_enabled: false,
  delivery_fee_incl_vat: "0.00",
  delivery_fee_vat: "0.00",
  deposit_total: "0.60",
  vat_total: "4.49",
  total_amount: "24.60",
  tax_config_confirmed: true,
  min_order_eur: "10.00",
  meets_min_order: true,
  free_delivery_applied: false,
};

const CONFIRM_RESPONSE: CheckoutConfirmResponse = {
  order_id: ORDER_ID,
  order_number: "ORD-1042",
  status: "PENDING_PAYMENT",
  fulfilment_type: "COLLECTION",
  slot_id: SLOT_ID,
  address_id: null,
  normalized_eircode: null,
  pickup_code: "PICK77",
  promo_code: null,
  subtotal_incl_vat: "24.00",
  discount_amount: "0.00",
  loyalty_points_redeemed: 0,
  loyalty_discount_amount: "0.00",
  estimated_points_earned: 0,
  delivery_fee_incl_vat: "0.00",
  delivery_fee_vat: "0.00",
  deposit_total: "0.60",
  vat_total: "4.49",
  total_amount: "24.60",
  payment_intent_id: "pi_test_1042",
  client_secret: "pi_test_1042_secret_xyz",
  payment_status: "REQUIRES_PAYMENT",
  reservation_expires_at: "2026-12-05T09:30:00Z",
  created_at: "2026-12-05T09:15:00Z",
};

const CONFIRMED_ORDER_DETAIL: OrderDetailResponse = {
  id: ORDER_ID,
  order_number: "ORD-1042",
  customer_id: CUSTOMER_ID,
  slot_id: SLOT_ID,
  fulfilment_type: "COLLECTION",
  status: "CONFIRMED",
  subtotal_incl_vat: "24.00",
  discount_amount: "0.00",
  loyalty_points_redeemed: 0,
  loyalty_discount_amount: "0.00",
  delivery_fee_incl_vat: "0.00",
  delivery_fee_vat: "0.00",
  deposit_total: "0.60",
  vat_total: "4.49",
  total_amount: "24.60",
  item_count: 1,
  version: 2,
  slot: null,
  created_at: "2026-12-05T09:15:00Z",
  updated_at: "2026-12-05T09:16:00Z",
  promotion_id: null,
  customer_notes: "Collect at desk",
  items: [],
  delivery_fulfilment: null,
  collection_fulfilment: {
    status: "STAGING",
    pickup_code: "PICK77",
    staging_zone: null,
    ready_at: null,
    collected_at: null,
    verified_by_user_id: null,
  },
  status_history: [],
  payment: {
    id: "77771111-1111-4111-8111-111111111111",
    stripe_payment_intent_id: "pi_test_1042",
    status: "SUCCEEDED",
    amount_authorized: "24.60",
    amount_captured: "24.60",
    amount_refunded: "0.00",
    currency: "EUR",
    refunds: [],
  },
};

function makeJsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("Increment 3B Phase 2 — idempotent confirm, local payment simulation, and Stripe payment", () => {
  beforeEach(() => {
    clearGuestCartEntries();
    mockRouter.push.mockReset();
    currentSearchParams = new URLSearchParams("");
    delete (window as unknown as { Stripe?: unknown }).Stripe;
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    clearGuestCartEntries();
    delete (window as unknown as { Stripe?: unknown }).Stripe;
  });

  it("blocks checkout confirmation when payment_mode is UNCONFIGURED", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/customer/auth/me")) {
        return makeJsonResponse({
          authenticated: true,
          user: {
            id: CUSTOMER_ID,
            email: "aoife@example.ie",
            role: "CUSTOMER",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-01T10:00:00Z",
          },
          profile: PROFILE,
        });
      }
      if (url.endsWith("/api/cart")) {
        return makeJsonResponse(ACTIVE_CART);
      }
      if (url.endsWith("/api/checkout/config")) {
        return makeJsonResponse({
          payment_mode: "UNCONFIGURED",
          stripe_publishable_key: null,
          local_simulation_enabled: false,
        });
      }
      if (url.endsWith("/api/customer/addresses")) {
        return makeJsonResponse([]);
      }
      if (url.includes("/api/slots?")) {
        return makeJsonResponse(COLLECTION_SLOTS);
      }
      if (url.endsWith("/api/checkout/preview") && init?.method === "POST") {
        return makeJsonResponse(COLLECTION_PREVIEW);
      }
      return makeJsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCartProvider>
        <CheckoutWorkspace />
      </StorefrontCartProvider>,
    );

    fireEvent.click(await screen.findByRole("radio", { name: /store collection/i }));
    fireEvent.click(await screen.findByRole("radio", { name: /7 left/i }));

    await waitFor(() => {
      expect(
        screen.getByText(/online payments are currently unavailable in this environment/i),
      ).toBeInTheDocument();
      expect(screen.getByRole("button", { name: /place order/i })).toBeDisabled();
    });
  });

  it("reuses the same Idempotency-Key across confirm retries, regenerates on edits, and completes local simulated payment", async () => {
    let cartState: CartResponse = ACTIVE_CART;
    const confirmKeys: string[] = [];
    let confirmCalls = 0;

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/customer/auth/me")) {
        return makeJsonResponse({
          authenticated: true,
          user: {
            id: CUSTOMER_ID,
            email: "aoife@example.ie",
            role: "CUSTOMER",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-01T10:00:00Z",
          },
          profile: PROFILE,
        });
      }
      if (url.endsWith("/api/cart")) {
        return makeJsonResponse(cartState);
      }
      if (url.endsWith("/api/checkout/config")) {
        return makeJsonResponse({
          payment_mode: "LOCAL_SIMULATED",
          stripe_publishable_key: null,
          local_simulation_enabled: true,
        });
      }
      if (url.endsWith("/api/customer/addresses")) {
        return makeJsonResponse([]);
      }
      if (url.includes("/api/slots?")) {
        return makeJsonResponse(COLLECTION_SLOTS);
      }
      if (url.endsWith("/api/checkout/preview") && init?.method === "POST") {
        return makeJsonResponse(COLLECTION_PREVIEW);
      }
      if (url.endsWith("/api/checkout/confirm") && init?.method === "POST") {
        const headers = init.headers as Record<string, string>;
        confirmKeys.push(headers["Idempotency-Key"] ?? "");
        confirmCalls += 1;
        if (confirmCalls === 1) {
          return makeJsonResponse(
            { error: { code: "CHECKOUT_SERVICE_UNAVAILABLE", message: "Temporary timeout." } },
            503,
          );
        }
        cartState = EMPTY_CART;
        return makeJsonResponse(CONFIRM_RESPONSE, 201);
      }
      if (url.endsWith(`/api/orders/${ORDER_ID}/simulate-payment`) && init?.method === "POST") {
        return makeJsonResponse(CONFIRMED_ORDER_DETAIL);
      }
      return makeJsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCartProvider>
        <CheckoutWorkspace />
      </StorefrontCartProvider>,
    );

    fireEvent.click(await screen.findByRole("radio", { name: /store collection/i }));
    fireEvent.click(await screen.findByRole("radio", { name: /7 left/i }));

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /place order/i })).toBeEnabled();
    });

    // Attempt 1 fails with 503
    fireEvent.click(screen.getByRole("button", { name: /place order/i }));
    await waitFor(() => {
      expect(screen.getByText("Temporary timeout.")).toBeInTheDocument();
    });

    // Retry without edits -> exact same Idempotency-Key reused
    fireEvent.click(screen.getByRole("button", { name: /place order/i }));
    await waitFor(() => {
      expect(screen.getByText("ORD-1042")).toBeInTheDocument();
      expect(screen.getByText(/local development payment simulator/i)).toBeInTheDocument();
    });

    expect(confirmKeys).toHaveLength(2);
    expect(confirmKeys[0]).not.toBe("");
    expect(confirmKeys[0]).toBe(confirmKeys[1]);

    // Complete simulated payment
    fireEvent.click(screen.getByRole("button", { name: /complete simulated payment/i }));

    await waitFor(() => {
      expect(screen.getByText("CONFIRMED")).toBeInTheDocument();
      expect(screen.getByText("PICK77")).toBeInTheDocument();
      expect(screen.getByRole("link", { name: /view order details/i })).toHaveAttribute(
        "href",
        `/orders/${ORDER_ID}`,
      );
    });
  });

  it("generates a fresh Idempotency-Key if order notes change after failure, and handles Stripe Payment Element + sync-payment", async () => {
    let cartState: CartResponse = ACTIVE_CART;
    const confirmKeys: string[] = [];
    let confirmCalls = 0;

    const mountSpy = vi.fn();
    const destroySpy = vi.fn();
    const confirmPaymentMock = vi
      .fn()
      .mockResolvedValueOnce({ error: { message: "Your card was declined." } })
      .mockResolvedValueOnce({
        paymentIntent: { id: "pi_test_1042", status: "succeeded" },
      });

    (window as unknown as { Stripe: unknown }).Stripe = vi.fn(() => ({
      elements: vi.fn(() => ({
        create: vi.fn(() => ({
          mount: mountSpy,
          unmount: vi.fn(),
          destroy: destroySpy,
        })),
      })),
      confirmPayment: confirmPaymentMock,
    }));

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/customer/auth/me")) {
        return makeJsonResponse({
          authenticated: true,
          user: {
            id: CUSTOMER_ID,
            email: "aoife@example.ie",
            role: "CUSTOMER",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-01T10:00:00Z",
          },
          profile: PROFILE,
        });
      }
      if (url.endsWith("/api/cart")) {
        return makeJsonResponse(cartState);
      }
      if (url.endsWith("/api/checkout/config")) {
        return makeJsonResponse({
          payment_mode: "STRIPE",
          stripe_publishable_key: "pk_test_123",
          local_simulation_enabled: false,
        });
      }
      if (url.endsWith("/api/customer/addresses")) {
        return makeJsonResponse([]);
      }
      if (url.includes("/api/slots?")) {
        return makeJsonResponse(COLLECTION_SLOTS);
      }
      if (url.endsWith("/api/checkout/preview") && init?.method === "POST") {
        return makeJsonResponse(COLLECTION_PREVIEW);
      }
      if (url.endsWith("/api/checkout/confirm") && init?.method === "POST") {
        const headers = init.headers as Record<string, string>;
        confirmKeys.push(headers["Idempotency-Key"] ?? "");
        confirmCalls += 1;
        if (confirmCalls === 1) {
          return makeJsonResponse(
            { error: { code: "CHECKOUT_SERVICE_UNAVAILABLE", message: "Try again." } },
            503,
          );
        }
        cartState = EMPTY_CART;
        return makeJsonResponse(CONFIRM_RESPONSE, 201);
      }
      if (url.endsWith(`/api/orders/${ORDER_ID}/sync-payment`) && init?.method === "POST") {
        return makeJsonResponse(CONFIRMED_ORDER_DETAIL);
      }
      return makeJsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCartProvider>
        <CheckoutWorkspace />
      </StorefrontCartProvider>,
    );

    fireEvent.click(await screen.findByRole("radio", { name: /store collection/i }));
    fireEvent.click(await screen.findByRole("radio", { name: /7 left/i }));

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /place order/i })).toBeEnabled();
    });

    // Failed confirm
    fireEvent.click(screen.getByRole("button", { name: /place order/i }));
    await waitFor(() => {
      expect(screen.getByText("Try again.")).toBeInTheDocument();
    });

    // User modifies customer notes -> mints a brand-new Idempotency-Key
    fireEvent.change(screen.getByLabelText(/order notes/i), {
      target: { value: "Collect at desk" },
    });
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /place order/i })).toBeEnabled();
    });
    fireEvent.click(screen.getByRole("button", { name: /place order/i }));

    await waitFor(() => {
      expect(mountSpy).toHaveBeenCalledTimes(1);
      expect(screen.getByRole("button", { name: /pay €24\.60/i })).toBeInTheDocument();
    });
    expect(confirmKeys).toHaveLength(2);
    expect(confirmKeys[0]).not.toBe(confirmKeys[1]);

    // First Stripe confirmPayment declines cleanly without re-creating order
    fireEvent.click(screen.getByRole("button", { name: /pay €24\.60/i }));
    await waitFor(() => {
      expect(screen.getByText("Your card was declined.")).toBeInTheDocument();
    });
    expect(confirmCalls).toBe(2);

    // Retry Stripe payment -> succeeds and converges via sync-payment
    fireEvent.click(screen.getByRole("button", { name: /pay €24\.60/i }));
    await waitFor(() => {
      expect(screen.getByText("CONFIRMED")).toBeInTheDocument();
      expect(screen.getByRole("link", { name: /view order details/i })).toHaveAttribute(
        "href",
        `/orders/${ORDER_ID}`,
      );
    });
  });

  it("synchronizes payment automatically when returning from a Stripe redirect (?order_id=...)", async () => {
    currentSearchParams = new URLSearchParams(`order_id=${ORDER_ID}&redirect_status=succeeded`);

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/customer/auth/me")) {
        return makeJsonResponse({
          authenticated: true,
          user: {
            id: CUSTOMER_ID,
            email: "aoife@example.ie",
            role: "CUSTOMER",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-01T10:00:00Z",
          },
          profile: PROFILE,
        });
      }
      if (url.endsWith("/api/cart")) {
        return makeJsonResponse(EMPTY_CART);
      }
      if (url.endsWith("/api/checkout/config")) {
        return makeJsonResponse({
          payment_mode: "STRIPE",
          stripe_publishable_key: "pk_test_123",
          local_simulation_enabled: false,
        });
      }
      if (url.endsWith("/api/customer/addresses")) {
        return makeJsonResponse([]);
      }
      if (url.endsWith(`/api/orders/${ORDER_ID}/sync-payment`) && init?.method === "POST") {
        return makeJsonResponse(CONFIRMED_ORDER_DETAIL);
      }
      return makeJsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCartProvider>
        <CheckoutWorkspace />
      </StorefrontCartProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText("ORD-1042")).toBeInTheDocument();
      expect(screen.getByText("CONFIRMED")).toBeInTheDocument();
      expect(screen.getByRole("link", { name: /view order details/i })).toHaveAttribute(
        "href",
        `/orders/${ORDER_ID}`,
      );
    });
  });

  it("recovers Stripe Payment Element after failed 3DS redirect/reload via payment-session and allows retry", async () => {
    currentSearchParams = new URLSearchParams(`order_id=${ORDER_ID}&redirect_status=failed`);

    const mountSpy = vi.fn();
    const confirmPaymentMock = vi.fn().mockResolvedValue({
      paymentIntent: { id: "pi_test_1042", status: "succeeded" },
    });
    (window as unknown as { Stripe: unknown }).Stripe = vi.fn(() => ({
      elements: vi.fn(() => ({
        create: vi.fn(() => ({
          mount: mountSpy,
          unmount: vi.fn(),
          destroy: vi.fn(),
        })),
      })),
      confirmPayment: confirmPaymentMock,
    }));

    const pendingOrderDetail: OrderDetailResponse = {
      ...CONFIRMED_ORDER_DETAIL,
      status: "PENDING_PAYMENT",
      payment: {
        ...CONFIRMED_ORDER_DETAIL.payment!,
        status: "REQUIRES_PAYMENT",
        amount_captured: "0.00",
      },
    };

    let syncCalls = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/customer/auth/me")) {
        return makeJsonResponse({
          authenticated: true,
          user: {
            id: CUSTOMER_ID,
            email: "aoife@example.ie",
            role: "CUSTOMER",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-01T10:00:00Z",
          },
          profile: PROFILE,
        });
      }
      if (url.endsWith("/api/cart")) {
        return makeJsonResponse(EMPTY_CART);
      }
      if (url.endsWith("/api/checkout/config")) {
        return makeJsonResponse({
          payment_mode: "STRIPE",
          stripe_publishable_key: "pk_test_123",
          local_simulation_enabled: false,
        });
      }
      if (url.endsWith("/api/customer/addresses")) {
        return makeJsonResponse([]);
      }
      if (url.endsWith(`/api/orders/${ORDER_ID}/sync-payment`) && init?.method === "POST") {
        syncCalls += 1;
        return makeJsonResponse(syncCalls === 1 ? pendingOrderDetail : CONFIRMED_ORDER_DETAIL);
      }
      if (url.endsWith(`/api/orders/${ORDER_ID}/payment-session`)) {
        return makeJsonResponse({
          order_id: ORDER_ID,
          order_number: "ORD-1042",
          payment_intent_id: "pi_test_1042",
          client_secret: "pi_test_1042_secret_recovered",
          stripe_status: "requires_payment_method",
          currency: "EUR",
          amount_eur: "24.60",
        });
      }
      return makeJsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCartProvider>
        <CheckoutWorkspace />
      </StorefrontCartProvider>,
    );

    await waitFor(() => {
      expect(mountSpy).toHaveBeenCalledTimes(1);
      expect(screen.getByRole("button", { name: /pay €24\.60/i })).toBeInTheDocument();
      expect(screen.getByText(/authentication did not complete/i)).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /pay €24\.60/i }));

    await waitFor(() => {
      expect(screen.getByText("CONFIRMED")).toBeInTheDocument();
    });
  });

  it("resets checkout auth state to guest if a checkout BFF request returns 401", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/customer/auth/me")) {
        return makeJsonResponse({
          authenticated: true,
          user: {
            id: CUSTOMER_ID,
            email: "aoife@example.ie",
            role: "CUSTOMER",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-01T10:00:00Z",
          },
          profile: PROFILE,
        });
      }
      if (url.endsWith("/api/cart")) {
        return makeJsonResponse(ACTIVE_CART);
      }
      if (url.endsWith("/api/checkout/config")) {
        return makeJsonResponse({
          payment_mode: "LOCAL_SIMULATED",
          stripe_publishable_key: null,
          local_simulation_enabled: true,
        });
      }
      if (url.endsWith("/api/customer/addresses")) {
        return makeJsonResponse([]);
      }
      if (url.includes("/api/slots?")) {
        return makeJsonResponse(COLLECTION_SLOTS);
      }
      if (url.endsWith("/api/checkout/preview") && init?.method === "POST") {
        return makeJsonResponse(COLLECTION_PREVIEW);
      }
      if (url.endsWith("/api/checkout/confirm") && init?.method === "POST") {
        return makeJsonResponse(
          { error: { code: "SESSION_EXPIRED", message: "Your session has expired." } },
          401,
        );
      }
      return makeJsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCartProvider>
        <CheckoutWorkspace />
      </StorefrontCartProvider>,
    );

    fireEvent.click(await screen.findByRole("radio", { name: /store collection/i }));
    fireEvent.click(await screen.findByRole("radio", { name: /7 left/i }));

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /place order/i })).toBeEnabled();
    });

    fireEvent.click(screen.getByRole("button", { name: /place order/i }));

    await waitFor(() => {
      expect(screen.getByRole("link", { name: /sign in to continue checkout/i })).toHaveAttribute(
        "href",
        "/account?next=/checkout",
      );
    });
  });

  it("does not re-fetch checkout preview while typing notes and refreshes cart on 422 PAYMENT_REJECTED", async () => {
    let previewCalls = 0;
    let confirmCalls = 0;
    let cartCalls = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/customer/auth/me")) {
        return makeJsonResponse({
          authenticated: true,
          user: {
            id: CUSTOMER_ID,
            email: "aoife@example.ie",
            role: "CUSTOMER",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-01T10:00:00Z",
          },
          profile: PROFILE,
        });
      }
      if (url.endsWith("/api/cart")) {
        cartCalls += 1;
        if (confirmCalls > 0) {
          return makeJsonResponse({
            ...ACTIVE_CART,
            items: [],
            total_quantity: "0",
            subtotal_incl_vat: "0.00",
            subtotal_after_promo_incl_vat: "0.00",
            total_deposit_amount: "0.00",
          });
        }
        return makeJsonResponse(ACTIVE_CART);
      }
      if (url.endsWith("/api/checkout/config")) {
        return makeJsonResponse({
          payment_mode: "LOCAL_SIMULATED",
          stripe_publishable_key: null,
          local_simulation_enabled: true,
        });
      }
      if (url.endsWith("/api/customer/addresses")) {
        return makeJsonResponse([]);
      }
      if (url.includes("/api/slots?")) {
        return makeJsonResponse(COLLECTION_SLOTS);
      }
      if (url.endsWith("/api/checkout/preview") && init?.method === "POST") {
        previewCalls += 1;
        return makeJsonResponse(COLLECTION_PREVIEW);
      }
      if (url.endsWith("/api/checkout/confirm") && init?.method === "POST") {
        confirmCalls += 1;
        return makeJsonResponse(
          {
            error: {
              code: "PAYMENT_REJECTED",
              message: "Payment provider rejected order confirmation.",
            },
          },
          422,
        );
      }
      return makeJsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCartProvider>
        <CheckoutWorkspace />
      </StorefrontCartProvider>,
    );

    fireEvent.click(await screen.findByRole("radio", { name: /store collection/i }));
    fireEvent.click(await screen.findByRole("radio", { name: /7 left/i }));

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /place order/i })).toBeEnabled();
    });
    const baselinePreviews = previewCalls;
    const baselineCartCalls = cartCalls;

    const notesInput = screen.getByLabelText(/order notes for picker/i);
    fireEvent.change(notesInput, { target: { value: "Ring bell" } });
    fireEvent.change(notesInput, { target: { value: "Ring bell twice" } });
    expect(previewCalls).toBe(baselinePreviews);

    fireEvent.click(screen.getByRole("button", { name: /place order/i }));
    await waitFor(() => {
      expect(confirmCalls).toBe(1);
      expect(cartCalls).toBeGreaterThan(baselineCartCalls);
    });
    expect(
      await screen.findByText("Payment provider rejected order confirmation."),
    ).toBeVisible();
  });

  it("disables simulated payment completion and renders catalogue recovery link on 409 RESERVATION_EXPIRED", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/customer/auth/me")) {
        return makeJsonResponse({
          authenticated: true,
          user: {
            id: CUSTOMER_ID,
            email: "aoife@example.ie",
            role: "CUSTOMER",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-01T10:00:00Z",
          },
          profile: PROFILE,
        });
      }
      if (url.endsWith("/api/cart")) {
        return makeJsonResponse(ACTIVE_CART);
      }
      if (url.endsWith("/api/checkout/config")) {
        return makeJsonResponse({
          payment_mode: "LOCAL_SIMULATED",
          stripe_publishable_key: null,
          local_simulation_enabled: true,
        });
      }
      if (url.endsWith("/api/customer/addresses")) {
        return makeJsonResponse([]);
      }
      if (url.includes("/api/slots?")) {
        return makeJsonResponse(COLLECTION_SLOTS);
      }
      if (url.endsWith("/api/checkout/preview") && init?.method === "POST") {
        return makeJsonResponse(COLLECTION_PREVIEW);
      }
      if (url.endsWith("/api/checkout/confirm") && init?.method === "POST") {
        return makeJsonResponse(
          {
            order_id: ORDER_ID,
            order_number: "GS-2026-EXP01",
            status: "PENDING_PAYMENT",
            payment_status: "REQUIRES_PAYMENT",
            total_amount: "24.60",
            payment_intent_id: "pi_sim_exp01",
            client_secret: null,
            reservation_expires_at: "2026-12-06T12:15:00Z",
          },
          201,
        );
      }
      if (url.endsWith(`/api/orders/${ORDER_ID}/simulate-payment`) && init?.method === "POST") {
        return makeJsonResponse(
          {
            error: {
              code: "RESERVATION_EXPIRED",
              message:
                "Order reservation expired before payment completed; stock and slot holds have been released.",
            },
          },
          409,
        );
      }
      return makeJsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCartProvider>
        <CheckoutWorkspace />
      </StorefrontCartProvider>,
    );

    fireEvent.click(await screen.findByRole("radio", { name: /store collection/i }));
    fireEvent.click(await screen.findByRole("radio", { name: /7 left/i }));
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /place order/i })).toBeEnabled();
    });
    fireEvent.click(screen.getByRole("button", { name: /place order/i }));

    const payBtn = await screen.findByRole("button", { name: /complete simulated payment/i });
    fireEvent.click(payBtn);

    expect(
      await screen.findByText(/order reservation expired before payment completed/i),
    ).toBeVisible();
    await waitFor(() => {
      expect(payBtn).toBeDisabled();
    });
    const recoveryLink = screen.getByRole("link", { name: /browse catalogue/i });
    expect(recoveryLink).toHaveAttribute("href", "/catalogue");
  });
});
