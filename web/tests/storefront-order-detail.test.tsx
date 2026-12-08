import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

import { StorefrontCartProvider } from "@/components/storefront/cart-provider";
import { OrderDetailWorkspace } from "@/components/storefront/order-detail-workspace";
import type { CheckoutPaymentConfigResponse } from "@/lib/checkout/types";
import type { OrderDetailResponse } from "@/lib/orders/types";

const ORDER_ID = "11111111-1111-4111-8111-111111111111";
const CUSTOMER_ID = "88888888-8888-4888-8888-888888888888";
const SLOT_ID = "aaaa1111-1111-4111-8111-111111111111";

const AUTHENTICATED_SESSION = {
  authenticated: true,
  user: {
    id: CUSTOMER_ID,
    email: "aoife@example.ie",
    role: "CUSTOMER",
    is_active: true,
    email_verified_at: null,
    created_at: "2026-12-01T10:00:00Z",
  },
  profile: {
    id: "77777777-7777-4777-8777-777777777777",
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
  },
};

function makeOrderDetail(overrides: Partial<OrderDetailResponse> = {}): OrderDetailResponse {
  const futureCutoff = new Date(Date.now() + 3 * 60 * 60 * 1000).toISOString();
  const futureStart = new Date(Date.now() + 6 * 60 * 60 * 1000).toISOString();
  const futureEnd = new Date(Date.now() + 8 * 60 * 60 * 1000).toISOString();

  return {
    id: ORDER_ID,
    order_number: "ORD-20261205-0001",
    customer_id: CUSTOMER_ID,
    status: "CONFIRMED",
    fulfilment_type: "DELIVERY",
    slot_id: SLOT_ID,
    slot: {
      id: SLOT_ID,
      slot_type: "DELIVERY",
      slot_date: "2026-12-06",
      starts_at: futureStart,
      ends_at: futureEnd,
      cutoff_at: futureCutoff,
    },
    customer_notes: "Ring doorbell twice please",
    item_count: 2,
    subtotal_incl_vat: "18.50",
    discount_amount: "2.00",
    loyalty_points_redeemed: 0,
    loyalty_discount_amount: "0.00",
    delivery_fee_incl_vat: "4.99",
    delivery_fee_vat: "0.93",
    deposit_total: "0.15",
    vat_total: "2.40",
    total_amount: "21.64",
    promotion_id: null,
    version: 2,
    created_at: "2026-12-05T11:30:00Z",
    updated_at: "2026-12-05T11:32:00Z",
    items: [
      {
        id: "item-1",
        product_id: "prod-1",
        sku_snapshot: "DAI-MILK-001",
        product_name_snapshot: "Avonmore Fresh Milk 2L",
        pricing_unit: "UNIT",
        ordered_qty: "2.000",
        picked_qty: "2.000",
        actual_weight_grams: null,
        unit_price_incl_vat: "3.00",
        vat_rate: "0.0000",
        vat_amount: "0.00",
        deposit_amount: "0.00",
        discount_allocated: "0.00",
        line_total: "6.00",
        pick_status: "PICKED",
        substitution_pref: "REFUND",
        tax_category_code_snapshot: "ZERO_0",
        substitution: null,
      },
      {
        id: "item-2",
        product_id: "prod-2",
        sku_snapshot: "MEAT-BF-002",
        product_name_snapshot: "Irish Grass-Fed Striploin",
        pricing_unit: "KG",
        ordered_qty: "1.000",
        picked_qty: "0.950",
        actual_weight_grams: 950,
        unit_price_incl_vat: "12.50",
        vat_rate: "0.1350",
        vat_amount: "1.49",
        deposit_amount: "0.15",
        discount_allocated: "2.00",
        line_total: "12.50",
        pick_status: "SUBSTITUTED",
        substitution_pref: "ALLOW_SIMILAR",
        tax_category_code_snapshot: "REDUCED_13_5",
        substitution: {
          id: "sub-1",
          order_item_id: "item-2",
          original_product_id: "prod-2",
          substitute_product_id: "prod-3",
          substitute_name_snapshot: "Dry-Aged Ribeye Steak",
          original_unit_price: "12.50",
          substitute_unit_price: "11.50",
          refund_delta_eur: "1.00",
          picker_user_id: "picker-1",
          created_at: "2026-12-05T12:15:00Z",
        },
      },
    ],
    delivery_fulfilment: {
      recipient_name: "Aoife Byrne",
      phone: "+353871234567",
      line_1: "14 Grafton Street",
      line_2: "Apt 3",
      city: "Dublin 2",
      county: "Co. Dublin",
      eircode: "D02 X285",
      delivery_notes: "Leave inside porch",
      status: "OUT_FOR_DELIVERY",
      driver_name: "Liam O'Connor",
      dispatched_at: "2026-12-05T13:00:00Z",
      delivered_at: null,
      pii_masked_at: null,
      attempts: [
        {
          id: "att-1",
          order_id: ORDER_ID,
          attempt_number: 1,
          outcome: "OUT_FOR_DELIVERY",
          driver_name: "Liam O'Connor",
          failure_reason: null,
          dispatched_at: "2026-12-05T13:00:00Z",
          completed_at: null,
          dispatched_by_user_id: "disp-1",
          completed_by_user_id: null,
        },
      ],
    },
    collection_fulfilment: null,
    payment: {
      id: "pay-1",
      stripe_payment_intent_id: "pi_test_12345",
      currency: "EUR",
      status: "SUCCEEDED",
      amount_authorized: "21.64",
      amount_captured: "21.64",
      amount_refunded: "1.00",
      refunds: [
        {
          id: "ref-1",
          amount: "1.00",
          status: "SUCCEEDED",
          reason: "Substitution price difference refund",
          stripe_refund_id: "re_test_999",
          initiated_by_user_id: null,
          created_at: "2026-12-05T12:20:00Z",
        },
      ],
    },
    status_history: [
      {
        id: "hist-1",
        from_status: null,
        to_status: "PENDING_PAYMENT",
        reason: "Checkout initiated",
        changed_by_user_id: CUSTOMER_ID,
        created_at: "2026-12-05T11:30:00Z",
      },
      {
        id: "hist-2",
        from_status: "PENDING_PAYMENT",
        to_status: "CONFIRMED",
        reason: "Payment verified",
        changed_by_user_id: CUSTOMER_ID,
        created_at: "2026-12-05T11:32:00Z",
      },
    ],
    ...overrides,
  };
}

function renderOrderDetail(orderId = ORDER_ID) {
  return render(
    <StorefrontCartProvider>
      <OrderDetailWorkspace orderId={orderId} />
    </StorefrontCartProvider>,
  );
}

describe("OrderDetailWorkspace", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("shows a guest sign-in gate with redirect back to the order URL", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/customer/auth/me") {
        return Response.json({ authenticated: false, user: null, profile: null }, { status: 200 });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderOrderDetail();

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /sign in to view this order/i })).toBeTruthy();
    });

    expect(screen.getByRole("link", { name: /sign in to view order/i }).getAttribute("href")).toBe(
      `/account?next=/orders/${ORDER_ID}`,
    );
  });

  it("handles 404 not-found and transient error retry cleanly", async () => {
    let attempts = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/customer/auth/me") {
        return Response.json(AUTHENTICATED_SESSION, { status: 200 });
      }
      if (url === "/api/cart") {
        return Response.json({ items: [], subtotal_incl_vat: "0.00", total_incl_vat: "0.00" }, { status: 200 });
      }
      if (url === `/api/orders/${ORDER_ID}`) {
        attempts += 1;
        if (attempts === 1) {
          return Response.json(
            { error: { code: "UPSTREAM_ERROR", message: "Temporary gateway error." } },
            { status: 503 },
          );
        }
        return Response.json(
          { error: { code: "ORDER_NOT_FOUND", message: "Order not found." } },
          { status: 404 },
        );
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderOrderDetail();

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("Temporary gateway error.");
    });

    fireEvent.click(screen.getByRole("button", { name: /retry/i }));

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /order not found/i })).toBeTruthy();
    });
    expect(screen.getByRole("link", { name: /back to orders/i }).getAttribute("href")).toBe("/orders");
  });

  it("renders full delivery order details including substitutions, attempts, refunds, and history", async () => {
    const order = makeOrderDetail({ status: "OUT_FOR_DELIVERY" });

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/customer/auth/me") {
        return Response.json(AUTHENTICATED_SESSION, { status: 200 });
      }
      if (url === "/api/cart") {
        return Response.json({ items: [], subtotal_incl_vat: "0.00", total_incl_vat: "0.00" }, { status: 200 });
      }
      if (url === `/api/orders/${ORDER_ID}`) {
        return Response.json(order, { status: 200 });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderOrderDetail();

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "ORD-20261205-0001" })).toBeTruthy();
    });

    expect(screen.getByText("Ring doorbell twice please")).toBeTruthy();
    expect(screen.getByText(/refund if unavailable/i)).toBeTruthy();
    expect(screen.getByText("Avonmore Fresh Milk 2L")).toBeTruthy();
    expect(screen.getByText("Irish Grass-Fed Striploin")).toBeTruthy();
    expect(screen.getByText(/Dry-Aged Ribeye Steak/)).toBeTruthy();
    expect(screen.getByText(/950 g/i)).toBeTruthy();
    expect(screen.getByText(/14 Grafton Street/)).toBeTruthy();
    expect(screen.getByText(/D02 X285/)).toBeTruthy();
    expect(screen.getAllByText(/Liam O'Connor/).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/Substitution price difference refund/)).toBeTruthy();
    expect(screen.getAllByText("€21.64").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("Payment verified")).toBeTruthy();
    expect(
      screen.getByText(/can only be cancelled while confirmed and before the slot cutoff/i),
    ).toBeTruthy();
  });

  it("renders Click & Collect pickup code and staging zone", async () => {
    const collectionOrder = makeOrderDetail({
      fulfilment_type: "COLLECTION",
      status: "READY_FOR_COLLECTION",
      delivery_fulfilment: null,
      collection_fulfilment: {
        status: "READY",
        pickup_code: "C4829",
        staging_zone: "Chilled Locker B2",
        ready_at: "2026-12-05T13:45:00Z",
        collected_at: null,
        verified_by_user_id: null,
      },
    });

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/customer/auth/me") {
        return Response.json(AUTHENTICATED_SESSION, { status: 200 });
      }
      if (url === "/api/cart") {
        return Response.json({ items: [], subtotal_incl_vat: "0.00", total_incl_vat: "0.00" }, { status: 200 });
      }
      if (url === `/api/orders/${ORDER_ID}`) {
        return Response.json(collectionOrder, { status: 200 });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderOrderDetail();

    await waitFor(() => {
      expect(screen.getByText("C4829")).toBeTruthy();
    });
    expect(screen.getByText(/Chilled Locker B2/)).toBeTruthy();
    expect(screen.getByText("Ready for Pickup")).toBeTruthy();
  });

  it("supports authoritative payment sync for Stripe PENDING_PAYMENT orders", async () => {
    const pendingOrder = makeOrderDetail({
      status: "PENDING_PAYMENT",
      payment: {
        id: "pay-1",
        stripe_payment_intent_id: "pi_pending_123",
        currency: "EUR",
        status: "REQUIRES_PAYMENT",
        amount_authorized: "21.64",
        amount_captured: "0.00",
        amount_refunded: "0.00",
        refunds: [],
      },
    });
    const confirmedOrder = makeOrderDetail({ status: "CONFIRMED" });
    const stripeConfig: CheckoutPaymentConfigResponse = {
      payment_mode: "STRIPE",
      local_simulation_enabled: false,
      stripe_publishable_key: "pk_test_123",
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/customer/auth/me") {
        return Response.json(AUTHENTICATED_SESSION, { status: 200 });
      }
      if (url === "/api/cart") {
        return Response.json({ items: [], subtotal_incl_vat: "0.00", total_incl_vat: "0.00" }, { status: 200 });
      }
      if (url === `/api/orders/${ORDER_ID}`) {
        return Response.json(pendingOrder, { status: 200 });
      }
      if (url === "/api/checkout/config") {
        return Response.json(stripeConfig, { status: 200 });
      }
      if (url === `/api/orders/${ORDER_ID}/payment-session`) {
        return Response.json(
          {
            error: {
              code: "PAYMENT_STATUS_CONVERGE_REQUIRED",
              message: "Payment is already processing or completed; verify payment status.",
            },
          },
          { status: 409 },
        );
      }
      if (url === `/api/orders/${ORDER_ID}/sync-payment` && init?.method === "POST") {
        return Response.json(confirmedOrder, { status: 200 });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderOrderDetail();

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /verify payment status/i })).toBeTruthy();
    });

    fireEvent.click(screen.getByRole("button", { name: /verify payment status/i }));

    await waitFor(() => {
      expect(screen.getByText("Confirmed")).toBeTruthy();
    });
    expect(screen.queryByRole("button", { name: /verify payment status/i })).toBeNull();
  });

  it("supports local simulated payment completion for PENDING_PAYMENT orders", async () => {
    const pendingOrder = makeOrderDetail({
      status: "PENDING_PAYMENT",
      payment: {
        id: "pay-1",
        stripe_payment_intent_id: "pi_local_sim_123",
        currency: "EUR",
        status: "REQUIRES_PAYMENT",
        amount_authorized: "21.64",
        amount_captured: "0.00",
        amount_refunded: "0.00",
        refunds: [],
      },
    });
    const confirmedOrder = makeOrderDetail({ status: "CONFIRMED" });
    const simConfig: CheckoutPaymentConfigResponse = {
      payment_mode: "LOCAL_SIMULATED",
      local_simulation_enabled: true,
      stripe_publishable_key: null,
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/customer/auth/me") {
        return Response.json(AUTHENTICATED_SESSION, { status: 200 });
      }
      if (url === "/api/cart") {
        return Response.json({ items: [], subtotal_incl_vat: "0.00", total_incl_vat: "0.00" }, { status: 200 });
      }
      if (url === `/api/orders/${ORDER_ID}`) {
        return Response.json(pendingOrder, { status: 200 });
      }
      if (url === "/api/checkout/config") {
        return Response.json(simConfig, { status: 200 });
      }
      if (url === `/api/orders/${ORDER_ID}/simulate-payment` && init?.method === "POST") {
        return Response.json(confirmedOrder, { status: 200 });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderOrderDetail();

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /complete simulated payment/i })).toBeTruthy();
    });

    fireEvent.click(screen.getByRole("button", { name: /complete simulated payment/i }));

    await waitFor(() => {
      expect(screen.getByText("Confirmed")).toBeTruthy();
    });
  });

  it("cancels a confirmed order before slot cutoff with inline confirmation and reason", async () => {
    const confirmedOrder = makeOrderDetail({ status: "CONFIRMED" });
    const cancelledOrder = makeOrderDetail({
      status: "CANCELLED",
      status_history: [
        ...confirmedOrder.status_history,
        {
          id: "hist-3",
          from_status: "CONFIRMED",
          to_status: "CANCELLED",
          reason: "Plans changed",
          changed_by_user_id: CUSTOMER_ID,
          created_at: "2026-12-05T11:45:00Z",
        },
      ],
    });

    let cancelBody: unknown = null;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/customer/auth/me") {
        return Response.json(AUTHENTICATED_SESSION, { status: 200 });
      }
      if (url === "/api/cart") {
        return Response.json({ items: [], subtotal_incl_vat: "0.00", total_incl_vat: "0.00" }, { status: 200 });
      }
      if (url === `/api/orders/${ORDER_ID}`) {
        return Response.json(confirmedOrder, { status: 200 });
      }
      if (url === `/api/orders/${ORDER_ID}/cancel` && init?.method === "POST") {
        cancelBody = JSON.parse(String(init.body ?? "{}"));
        return Response.json(cancelledOrder, { status: 200 });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderOrderDetail();

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /cancel order/i })).toBeTruthy();
    });

    fireEvent.click(screen.getByRole("button", { name: /cancel order/i }));
    fireEvent.change(screen.getByLabelText(/cancellation reason/i), {
      target: { value: "Plans changed" },
    });
    fireEvent.click(screen.getByRole("button", { name: /confirm cancellation/i }));

    await waitFor(() => {
      expect(screen.getByText("Cancelled")).toBeTruthy();
    });

    expect(cancelBody).toEqual({ reason: "Plans changed" });
    expect(screen.getByText("Plans changed")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /confirm cancellation/i })).toBeNull();
  });

  it("blocks cancellation in the UI once the slot cutoff has passed", async () => {
    const pastCutoff = new Date(Date.now() - 60 * 60 * 1000).toISOString();
    const lockedOrder = makeOrderDetail({
      status: "CONFIRMED",
      slot: {
        id: SLOT_ID,
        slot_type: "DELIVERY",
        slot_date: "2026-12-05",
        starts_at: new Date(Date.now() + 2 * 60 * 60 * 1000).toISOString(),
        ends_at: new Date(Date.now() + 4 * 60 * 60 * 1000).toISOString(),
        cutoff_at: pastCutoff,
      },
    });

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/customer/auth/me") {
        return Response.json(AUTHENTICATED_SESSION, { status: 200 });
      }
      if (url === "/api/cart") {
        return Response.json({ items: [], subtotal_incl_vat: "0.00", total_incl_vat: "0.00" }, { status: 200 });
      }
      if (url === `/api/orders/${ORDER_ID}`) {
        return Response.json(lockedOrder, { status: 200 });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderOrderDetail();

    await waitFor(() => {
      expect(screen.getByText(/cancellation cutoff.*has passed/i)).toBeTruthy();
    });

    const cancelButton = screen.getByRole("button", { name: /cancel order/i }) as HTMLButtonElement;
    expect(cancelButton.disabled).toBe(true);
  });

  it("refreshes the order and surfaces backend error if cutoff passes concurrently before cancel submit", async () => {
    const initialOrder = makeOrderDetail({ status: "CONFIRMED" });
    const progressedOrder = makeOrderDetail({ status: "PICKING" });
    let detailCalls = 0;

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/customer/auth/me") {
        return Response.json(AUTHENTICATED_SESSION, { status: 200 });
      }
      if (url === "/api/cart") {
        return Response.json({ items: [], subtotal_incl_vat: "0.00", total_incl_vat: "0.00" }, { status: 200 });
      }
      if (url === `/api/orders/${ORDER_ID}`) {
        detailCalls += 1;
        return Response.json(detailCalls === 1 ? initialOrder : progressedOrder, { status: 200 });
      }
      if (url === `/api/orders/${ORDER_ID}/cancel` && init?.method === "POST") {
        return Response.json(
          {
            error: {
              code: "CANCELLATION_CUTOFF_PASSED",
              message: "Cancellation cutoff has already passed.",
            },
          },
          { status: 422 },
        );
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderOrderDetail();

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /cancel order/i })).toBeTruthy();
    });

    fireEvent.click(screen.getByRole("button", { name: /cancel order/i }));
    fireEvent.click(screen.getByRole("button", { name: /confirm cancellation/i }));

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(
        "Cancellation cutoff has already passed.",
      );
    });

    await waitFor(() => {
      expect(screen.getByText("Picking")).toBeTruthy();
    });
  });

  it("automatically disables cancellation when the slot cutoff passes while viewing the order", async () => {
    const imminentCutoff = new Date(Date.now() + 90).toISOString();
    const order = makeOrderDetail({
      status: "CONFIRMED",
      slot: {
        id: SLOT_ID,
        slot_type: "DELIVERY",
        slot_date: "2026-12-06",
        starts_at: new Date(Date.now() + 3 * 60 * 60 * 1000).toISOString(),
        ends_at: new Date(Date.now() + 5 * 60 * 60 * 1000).toISOString(),
        cutoff_at: imminentCutoff,
      },
    });

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/customer/auth/me") {
        return Response.json(AUTHENTICATED_SESSION, { status: 200 });
      }
      if (url === "/api/cart") {
        return Response.json({ items: [], subtotal_incl_vat: "0.00", total_incl_vat: "0.00" }, { status: 200 });
      }
      if (url === `/api/orders/${ORDER_ID}`) {
        return Response.json(order, { status: 200 });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderOrderDetail();

    await waitFor(() => {
      const btn = screen.getByRole("button", { name: /cancel order/i }) as HTMLButtonElement;
      expect(btn.disabled).toBe(false);
    });

    await waitFor(
      () => {
        expect(screen.getByText(/cancellation cutoff.*has passed/i)).toBeTruthy();
        const btn = screen.getByRole("button", { name: /cancel order/i }) as HTMLButtonElement;
        expect(btn.disabled).toBe(true);
      },
      { timeout: 2000 },
    );
  });

  it("offers a Retry Payment Options control when /api/checkout/config fails for PENDING_PAYMENT orders", async () => {
    const pendingOrder = makeOrderDetail({
      status: "PENDING_PAYMENT",
      payment: {
        id: "pay-1",
        stripe_payment_intent_id: "pi_local_sim_123",
        currency: "EUR",
        status: "REQUIRES_PAYMENT",
        amount_authorized: "21.64",
        amount_captured: "0.00",
        amount_refunded: "0.00",
        refunds: [],
      },
    });
    const simConfig: CheckoutPaymentConfigResponse = {
      payment_mode: "LOCAL_SIMULATED",
      local_simulation_enabled: true,
      stripe_publishable_key: null,
    };
    let configCalls = 0;

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/customer/auth/me") {
        return Response.json(AUTHENTICATED_SESSION, { status: 200 });
      }
      if (url === "/api/cart") {
        return Response.json({ items: [], subtotal_incl_vat: "0.00", total_incl_vat: "0.00" }, { status: 200 });
      }
      if (url === `/api/orders/${ORDER_ID}`) {
        return Response.json(pendingOrder, { status: 200 });
      }
      if (url === "/api/checkout/config") {
        configCalls += 1;
        if (configCalls === 1) {
          return Response.json(
            { error: { code: "CONFIG_ERROR", message: "Payment config temporarily unavailable." } },
            { status: 503 },
          );
        }
        return Response.json(simConfig, { status: 200 });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderOrderDetail();

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(
        "Payment config temporarily unavailable.",
      );
    });
    expect(screen.getByRole("button", { name: /verify payment status/i })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /retry payment options/i }));

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /complete simulated payment/i })).toBeTruthy();
    });
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("retrieves payment-session on /orders/[orderId] reload and mounts Stripe Elements for retry", async () => {
    const mountSpy = vi.fn();
    const confirmPaymentMock = vi.fn().mockResolvedValue({
      paymentIntent: { id: "pi_retry_123", status: "succeeded" },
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

    const pendingOrder = makeOrderDetail({
      status: "PENDING_PAYMENT",
      payment: {
        id: "pay-1",
        stripe_payment_intent_id: "pi_retry_123",
        currency: "EUR",
        status: "REQUIRES_PAYMENT",
        amount_authorized: "21.64",
        amount_captured: "0.00",
        amount_refunded: "0.00",
        refunds: [],
      },
    });
    const confirmedOrder = makeOrderDetail({ status: "CONFIRMED" });
    const stripeConfig: CheckoutPaymentConfigResponse = {
      payment_mode: "STRIPE",
      local_simulation_enabled: false,
      stripe_publishable_key: "pk_test_123",
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/customer/auth/me") {
        return Response.json(AUTHENTICATED_SESSION, { status: 200 });
      }
      if (url === "/api/cart") {
        return Response.json({ items: [], subtotal_incl_vat: "0.00", total_incl_vat: "0.00" }, { status: 200 });
      }
      if (url === `/api/orders/${ORDER_ID}`) {
        return Response.json(pendingOrder, { status: 200 });
      }
      if (url === "/api/checkout/config") {
        return Response.json(stripeConfig, { status: 200 });
      }
      if (url === `/api/orders/${ORDER_ID}/payment-session`) {
        return Response.json(
          {
            order_id: ORDER_ID,
            order_number: "ORD-20261205-0001",
            payment_intent_id: "pi_retry_123",
            client_secret: "pi_retry_123_secret_retry",
            stripe_status: "requires_payment_method",
            currency: "EUR",
            amount_eur: "21.64",
          },
          { status: 200 },
        );
      }
      if (url === `/api/orders/${ORDER_ID}/sync-payment` && init?.method === "POST") {
        return Response.json(confirmedOrder, { status: 200 });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderOrderDetail();

    await waitFor(() => {
      expect(mountSpy).toHaveBeenCalledTimes(1);
      expect(screen.getByRole("button", { name: /pay €21\.64/i })).toBeTruthy();
    });

    fireEvent.click(screen.getByRole("button", { name: /pay €21\.64/i }));

    await waitFor(() => {
      expect(screen.getByText("Confirmed")).toBeTruthy();
    });
    delete (window as unknown as { Stripe?: unknown }).Stripe;
  });

  it("handles unusable canceled payment-session safely on /orders/[orderId]", async () => {
    const pendingOrder = makeOrderDetail({
      status: "PENDING_PAYMENT",
      payment: {
        id: "pay-1",
        stripe_payment_intent_id: "pi_canceled_123",
        currency: "EUR",
        status: "REQUIRES_PAYMENT",
        amount_authorized: "21.64",
        amount_captured: "0.00",
        amount_refunded: "0.00",
        refunds: [],
      },
    });
    const stripeConfig: CheckoutPaymentConfigResponse = {
      payment_mode: "STRIPE",
      local_simulation_enabled: false,
      stripe_publishable_key: "pk_test_123",
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/customer/auth/me") {
        return Response.json(AUTHENTICATED_SESSION, { status: 200 });
      }
      if (url === "/api/cart") {
        return Response.json({ items: [], subtotal_incl_vat: "0.00", total_incl_vat: "0.00" }, { status: 200 });
      }
      if (url === `/api/orders/${ORDER_ID}`) {
        return Response.json(pendingOrder, { status: 200 });
      }
      if (url === "/api/checkout/config") {
        return Response.json(stripeConfig, { status: 200 });
      }
      if (url === `/api/orders/${ORDER_ID}/payment-session`) {
        return Response.json(
          {
            error: {
              code: "PAYMENT_SESSION_UNUSABLE",
              message: "Payment session can no longer be retried.",
            },
          },
          { status: 409 },
        );
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderOrderDetail();

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("Payment session can no longer be retried.");
    });
    expect(screen.getByRole("button", { name: /verify payment status/i })).toBeTruthy();
  });

  it("allows retrying a transient /payment-session error via Retry Payment Session button", async () => {
    const pendingOrder = makeOrderDetail({
      status: "PENDING_PAYMENT",
      payment: {
        id: "77771111-1111-4111-8111-111111111111",
        stripe_payment_intent_id: "pi_retry_transient",
        status: "REQUIRES_PAYMENT",
        amount_authorized: "24.60",
        amount_captured: "0.00",
        amount_refunded: "0.00",
        currency: "EUR",
        refunds: [],
      },
    });
    const stripeConfig: CheckoutPaymentConfigResponse = {
      payment_mode: "STRIPE",
      local_simulation_enabled: false,
      stripe_publishable_key: "pk_test_123",
    };

    let sessionCalls = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/customer/auth/me") {
        return Response.json(AUTHENTICATED_SESSION, { status: 200 });
      }
      if (url === "/api/cart") {
        return Response.json({ items: [], subtotal_incl_vat: "0.00", total_incl_vat: "0.00" }, { status: 200 });
      }
      if (url === `/api/orders/${ORDER_ID}`) {
        return Response.json(pendingOrder, { status: 200 });
      }
      if (url === "/api/checkout/config") {
        return Response.json(stripeConfig, { status: 200 });
      }
      if (url === `/api/orders/${ORDER_ID}/payment-session`) {
        sessionCalls += 1;
        if (sessionCalls === 1) {
          return Response.json(
            { error: { code: "BACKEND_UNAVAILABLE", message: "Temporary Stripe gateway timeout." } },
            { status: 503 },
          );
        }
        return Response.json(
          {
            order_id: ORDER_ID,
            payment_intent_id: "pi_retry_transient",
            client_secret: "pi_retry_transient_secret_ok",
            stripe_status: "requires_payment_method",
          },
          { status: 200 },
        );
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderOrderDetail();

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("Temporary Stripe gateway timeout.");
    });

    fireEvent.click(screen.getByRole("button", { name: /retry payment session/i }));
    await waitFor(() => {
      expect(sessionCalls).toBe(2);
      expect(screen.queryByText("Temporary Stripe gateway timeout.")).not.toBeInTheDocument();
    });
  });
});
