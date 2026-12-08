import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

import { StorefrontCartProvider } from "@/components/storefront/cart-provider";
import { OrdersListWorkspace } from "@/components/storefront/orders-list-workspace";
import {
  DEFAULT_ORDERS_PAGE_SIZE,
  formatOrderQuantity,
  formatOrderStatusLabel,
  formatSubstitutionPrefLabel,
  getCancellationState,
} from "@/lib/orders/helpers";
import type { OrderListResponse, OrderSummaryResponse } from "@/lib/orders/types";

const CUSTOMER_ID = "88888888-8888-4888-8888-888888888888";
const ORDER_1_ID = "11111111-1111-4111-8111-111111111111";
const ORDER_2_ID = "22222222-2222-4222-8222-222222222222";
const SLOT_1_ID = "aaaa1111-1111-4111-8111-111111111111";
const SLOT_2_ID = "bbbb2222-2222-4222-8222-222222222222";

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

function makeOrderSummary(overrides: Partial<OrderSummaryResponse> = {}): OrderSummaryResponse {
  return {
    id: ORDER_1_ID,
    order_number: "ORD-20261205-0001",
    customer_id: CUSTOMER_ID,
    status: "CONFIRMED",
    fulfilment_type: "DELIVERY",
    slot_id: SLOT_1_ID,
    slot: {
      id: SLOT_1_ID,
      slot_type: "DELIVERY",
      slot_date: "2026-12-06",
      starts_at: "2026-12-06T10:00:00Z",
      ends_at: "2026-12-06T12:00:00Z",
      cutoff_at: "2026-12-06T07:00:00Z",
    },
    item_count: 3,
    subtotal_incl_vat: "24.00",
    discount_amount: "0.00",
    loyalty_points_redeemed: 0,
    loyalty_discount_amount: "0.00",
    delivery_fee_incl_vat: "4.99",
    delivery_fee_vat: "0.93",
    deposit_total: "0.30",
    vat_total: "4.10",
    total_amount: "29.29",
    version: 1,
    created_at: "2026-12-05T11:30:00Z",
    updated_at: "2026-12-05T11:32:00Z",
    ...overrides,
  };
}

function renderOrdersList() {
  return render(
    <StorefrontCartProvider>
      <OrdersListWorkspace />
    </StorefrontCartProvider>,
  );
}

describe("order helpers", () => {
  it("formats statuses, quantities, and cancellation eligibility around slot cutoff", () => {
    expect(formatOrderStatusLabel("PENDING_PAYMENT")).toBe("Pending Payment");
    expect(formatOrderStatusLabel("READY_FOR_COLLECTION")).toBe("Ready for Collection");
    expect(formatOrderQuantity("2.000", "UNIT")).toBe("2");
    expect(formatOrderQuantity("1.250", "KG")).toBe("1.25 kg");
    expect(formatSubstitutionPrefLabel("REFUND")).toBe("Refund if unavailable");
    expect(formatSubstitutionPrefLabel("ALLOW_SIMILAR")).toBe("Allow similar item");

    const beforeCutoff = Date.parse("2026-12-06T06:59:00Z");
    const atCutoff = Date.parse("2026-12-06T07:00:00Z");

    const confirmedOrder = {
      status: "CONFIRMED" as const,
      slot: {
        id: SLOT_1_ID,
        slot_type: "DELIVERY" as const,
        slot_date: "2026-12-06",
        starts_at: "2026-12-06T10:00:00Z",
        ends_at: "2026-12-06T12:00:00Z",
        cutoff_at: "2026-12-06T07:00:00Z",
      },
    };

    expect(getCancellationState(confirmedOrder, beforeCutoff).canCancel).toBe(true);
    expect(getCancellationState(confirmedOrder, atCutoff)).toMatchObject({
      canCancel: false,
      reasonCode: "CUTOFF_PASSED",
    });
    expect(getCancellationState({ status: "PICKING", slot: confirmedOrder.slot }, beforeCutoff)).toMatchObject({
      canCancel: false,
      reasonCode: "STATUS_LOCKED",
    });
  });
});

describe("OrdersListWorkspace", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("shows a guest sign-in gate redirecting back to /orders when unauthenticated", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/customer/auth/me") {
        return Response.json({ authenticated: false, user: null, profile: null }, { status: 200 });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderOrdersList();

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /sign in to view your orders/i })).toBeTruthy();
    });

    const signInLink = screen.getByRole("link", { name: /sign in to view orders/i });
    expect(signInLink.getAttribute("href")).toBe("/account?next=/orders");
    expect(fetchMock).not.toHaveBeenCalledWith(expect.stringContaining("/api/orders"));
  });

  it("renders empty state when the customer has no placed orders", async () => {
    const emptyList: OrderListResponse = {
      items: [],
      total: 0,
      limit: DEFAULT_ORDERS_PAGE_SIZE,
      offset: 0,
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/customer/auth/me") {
        return Response.json(AUTHENTICATED_SESSION, { status: 200 });
      }
      if (url === "/api/cart") {
        return Response.json({ items: [], subtotal_incl_vat: "0.00", total_incl_vat: "0.00" }, { status: 200 });
      }
      if (url.startsWith("/api/orders?")) {
        return Response.json(emptyList, { status: 200 });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderOrdersList();

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /no orders placed yet/i })).toBeTruthy();
    });

    expect(screen.getByRole("link", { name: /browse groceries/i }).getAttribute("href")).toBe(
      "/catalogue",
    );
  });

  it("renders error recovery state and retries loading order history", async () => {
    let ordersAttempts = 0;
    const recoveredList: OrderListResponse = {
      items: [makeOrderSummary()],
      total: 1,
      limit: DEFAULT_ORDERS_PAGE_SIZE,
      offset: 0,
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/customer/auth/me") {
        return Response.json(AUTHENTICATED_SESSION, { status: 200 });
      }
      if (url === "/api/cart") {
        return Response.json({ items: [], subtotal_incl_vat: "0.00", total_incl_vat: "0.00" }, { status: 200 });
      }
      if (url.startsWith("/api/orders?")) {
        ordersAttempts += 1;
        if (ordersAttempts === 1) {
          return Response.json(
            { error: { code: "ORDERS_UNAVAILABLE", message: "Orders service temporarily busy." } },
            { status: 503 },
          );
        }
        return Response.json(recoveredList, { status: 200 });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderOrdersList();

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("Orders service temporarily busy.");
    });

    fireEvent.click(screen.getByRole("button", { name: /retry/i }));

    await waitFor(() => {
      expect(screen.getByText("ORD-20261205-0001")).toBeTruthy();
    });
  });

  it("renders order cards with status, slot, totals, and paginates across limit/offset", async () => {
    const requestedUrls: string[] = [];

    const page1: OrderListResponse = {
      items: [
        makeOrderSummary({
          id: ORDER_1_ID,
          order_number: "ORD-20261205-0001",
          status: "PENDING_PAYMENT",
          fulfilment_type: "DELIVERY",
          item_count: 3,
          total_amount: "29.29",
        }),
      ],
      total: 11,
      limit: DEFAULT_ORDERS_PAGE_SIZE,
      offset: 0,
    };

    const page2: OrderListResponse = {
      items: [
        makeOrderSummary({
          id: ORDER_2_ID,
          order_number: "ORD-20261204-0098",
          status: "COLLECTED",
          fulfilment_type: "COLLECTION",
          slot_id: SLOT_2_ID,
          slot: {
            id: SLOT_2_ID,
            slot_type: "COLLECTION",
            slot_date: "2026-12-04",
            starts_at: "2026-12-04T15:00:00Z",
            ends_at: "2026-12-04T17:00:00Z",
            cutoff_at: "2026-12-04T12:00:00Z",
          },
          item_count: 1,
          total_amount: "14.50",
        }),
      ],
      total: 11,
      limit: DEFAULT_ORDERS_PAGE_SIZE,
      offset: DEFAULT_ORDERS_PAGE_SIZE,
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/customer/auth/me") {
        return Response.json(AUTHENTICATED_SESSION, { status: 200 });
      }
      if (url === "/api/cart") {
        return Response.json({ items: [], subtotal_incl_vat: "0.00", total_incl_vat: "0.00" }, { status: 200 });
      }
      if (url.startsWith("/api/orders?")) {
        requestedUrls.push(url);
        if (url.includes(`offset=${DEFAULT_ORDERS_PAGE_SIZE}`)) {
          return Response.json(page2, { status: 200 });
        }
        return Response.json(page1, { status: 200 });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderOrdersList();

    await waitFor(() => {
      expect(screen.getByText("ORD-20261205-0001")).toBeTruthy();
    });

    expect(screen.getByText("Pending Payment")).toBeTruthy();
    expect(screen.getByText("Home Delivery")).toBeTruthy();
    expect(screen.getByText("€29.29")).toBeTruthy();
    expect(screen.getByText(/showing 1–1 of 11 orders/i)).toBeTruthy();

    const firstDetailLink = screen.getByRole("link", { name: /complete payment|view order/i });
    expect(firstDetailLink.getAttribute("href")).toBe(`/orders/${ORDER_1_ID}`);

    const prevBtn = screen.getByRole("button", { name: /previous/i }) as HTMLButtonElement;
    const nextBtn = screen.getByRole("button", { name: /next/i }) as HTMLButtonElement;
    expect(prevBtn.disabled).toBe(true);
    expect(nextBtn.disabled).toBe(false);

    fireEvent.click(nextBtn);

    await waitFor(() => {
      expect(screen.getByText("ORD-20261204-0098")).toBeTruthy();
    });

    expect(requestedUrls).toEqual([
      `/api/orders?limit=${DEFAULT_ORDERS_PAGE_SIZE}&offset=0`,
      `/api/orders?limit=${DEFAULT_ORDERS_PAGE_SIZE}&offset=${DEFAULT_ORDERS_PAGE_SIZE}`,
    ]);
    expect(screen.getByText("Collected")).toBeTruthy();
    expect(screen.getByText("Click & Collect")).toBeTruthy();
    expect(screen.getByText("1 item")).toBeTruthy();
    expect(screen.getByRole("link", { name: /view order/i }).getAttribute("href")).toBe(
      `/orders/${ORDER_2_ID}`,
    );

    const prevAfter = screen.getByRole("button", { name: /previous/i }) as HTMLButtonElement;
    const nextAfter = screen.getByRole("button", { name: /next/i }) as HTMLButtonElement;
    expect(prevAfter.disabled).toBe(false);
    expect(nextAfter.disabled).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: /refresh/i }));
    await waitFor(() => {
      expect(requestedUrls.length).toBe(3);
    });
    expect(requestedUrls[2]).toBe(
      `/api/orders?limit=${DEFAULT_ORDERS_PAGE_SIZE}&offset=${DEFAULT_ORDERS_PAGE_SIZE}`,
    );
  });
});
