import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AdminOrdersWorkspace } from "@/components/admin/orders/admin-orders-workspace";
import type { AuthenticatedUser } from "@/lib/auth/roles";
import type {
  OrderDetailResponse,
  OrderListResponse,
  OrderSummaryResponse,
} from "@/lib/ops/types";

const replaceMock = vi.fn();
const mockRouter = {
  push: vi.fn(),
  replace: replaceMock,
  refresh: vi.fn(),
};

vi.mock("next/navigation", () => ({
  useRouter: () => mockRouter,
}));

const PICKER_USER: AuthenticatedUser = {
  id: "11111111-1111-1111-1111-111111111111",
  email: "picker@grocerystore.ie",
  role: "PICKER_STAFF",
  is_active: true,
  email_verified_at: null,
  created_at: "2026-12-01T10:00:00Z",
};

const MANAGER_USER: AuthenticatedUser = {
  ...PICKER_USER,
  id: "22222222-2222-2222-2222-222222222222",
  email: "manager@grocerystore.ie",
  role: "STORE_MANAGER",
};

const ORDER_ID = "33333333-3333-3333-3333-333333333333";
const SLOT_ID = "44444444-4444-4444-4444-444444444444";
const ITEM_1_ID = "55555555-5555-5555-5555-555555555555";
const ITEM_2_ID = "66666666-6666-6666-6666-666666666666";
const PROD_1_ID = "77777777-7777-7777-7777-777777777777";
const PROD_2_ID = "88888888-8888-8888-8888-888888888888";
const SUB_PROD_ID = "99999999-9999-9999-9999-999999999999";

function makeSummary(status: OrderSummaryResponse["status"]): OrderSummaryResponse {
  return {
    id: ORDER_ID,
    order_number: "ORD-20261207-1001",
    customer_id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
    slot_id: SLOT_ID,
    fulfilment_type: "DELIVERY",
    status,
    item_count: 2,
    subtotal_incl_vat: "9.50",
    delivery_fee_incl_vat: "3.00",
    delivery_fee_vat: "0.56",
    deposit_total: "0.30",
    discount_amount: "0.00",
    loyalty_points_redeemed: 0,
    loyalty_discount_amount: "0.00",
    vat_total: "1.20",
    total_amount: "12.80",
    version: 1,
    created_at: "2026-12-07T09:00:00Z",
    updated_at: "2026-12-07T09:05:00Z",
    slot: {
      id: SLOT_ID,
      slot_type: "DELIVERY",
      slot_date: "2026-12-08",
      starts_at: "2026-12-08T10:00:00Z",
      ends_at: "2026-12-08T12:00:00Z",
      cutoff_at: "2026-12-08T08:00:00Z",
    },
  };
}

function makeDetail(
  status: OrderDetailResponse["status"],
  itemOverrides: Partial<OrderDetailResponse["items"][number]>[] = [],
): OrderDetailResponse {
  const baseItems: OrderDetailResponse["items"] = [
    {
      id: ITEM_1_ID,
      product_id: PROD_1_ID,
      sku_snapshot: "MILK-1L",
      product_name_snapshot: "Whole Milk 1L",
      pricing_unit: "UNIT",
      ordered_qty: "2",
      picked_qty: null,
      actual_weight_grams: null,
      unit_price_incl_vat: "1.50",
      discount_allocated: "0.00",
      vat_rate: "0.00",
      vat_amount: "0.00",
      deposit_amount: "0.00",
      line_total: "3.00",
      substitution_pref: "REFUND",
      tax_category_code_snapshot: "ZERO",
      pick_status: "PENDING",
      substitution: null,
      ...itemOverrides[0],
    },
    {
      id: ITEM_2_ID,
      product_id: PROD_2_ID,
      sku_snapshot: "GINGER-6",
      product_name_snapshot: "Ginger Beer 6-Pack",
      pricing_unit: "UNIT",
      ordered_qty: "1",
      picked_qty: null,
      actual_weight_grams: null,
      unit_price_incl_vat: "6.50",
      discount_allocated: "0.00",
      vat_rate: "0.23",
      vat_amount: "1.22",
      deposit_amount: "0.30",
      line_total: "6.50",
      substitution_pref: "ALLOW_SIMILAR",
      tax_category_code_snapshot: "STANDARD",
      pick_status: "PENDING",
      substitution: null,
      ...itemOverrides[1],
    },
  ];

  return {
    ...makeSummary(status),
    promotion_id: null,
    customer_notes: "Leave by side gate",
    items: baseItems,
    delivery_fulfilment: {
      recipient_name: "Ciara O'Brien",
      phone: "+353871234567",
      line_1: "14 Grafton Street",
      line_2: null,
      city: "Dublin",
      county: "Dublin",
      eircode: "D02XY00",
      delivery_notes: "Ring bell",
      status: "PENDING",
      driver_name: null,
      dispatched_at: null,
      delivered_at: null,
      pii_masked_at: null,
      attempts: [],
    },
    collection_fulfilment: null,
    payment: {
      id: "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
      stripe_payment_intent_id: "pi_test_123",
      status: "AUTHORIZED",
      currency: "EUR",
      amount_authorized: "12.80",
      amount_captured: "0.00",
      amount_refunded: "0.00",
      refunds: [],
    },
    status_history: [
      {
        id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
        from_status: null,
        to_status: status,
        reason: "Order confirmed",
        changed_by_user_id: null,
        created_at: "2026-12-07T09:05:00Z",
      },
    ],
  };
}

describe("AdminOrdersWorkspace", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("allows PICKER_STAFF to search, start picking, pick & substitute items, pack, and hides Cancel Order", async () => {
    const user = userEvent.setup();
    let currentDetail = makeDetail("CONFIRMED");

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";

      if (url.startsWith("/api/admin/orders?") && method === "GET") {
        const listPayload: OrderListResponse = {
          items: [makeSummary(currentDetail.status)],
          total: 1,
          limit: 20,
          offset: 0,
        };
        return new Response(JSON.stringify(listPayload), { status: 200 });
      }
      if (url === `/api/admin/orders/${ORDER_ID}` && method === "GET") {
        return new Response(JSON.stringify(currentDetail), { status: 200 });
      }
      if (url === `/api/admin/orders/${ORDER_ID}/status` && method === "PATCH") {
        const body = JSON.parse(String(init?.body ?? "{}")) as { to_status: OrderDetailResponse["status"] };
        currentDetail = { ...currentDetail, status: body.to_status };
        return new Response(JSON.stringify(currentDetail), { status: 200 });
      }
      if (url === `/api/admin/orders/${ORDER_ID}/items/${ITEM_1_ID}/pick` && method === "POST") {
        currentDetail = makeDetail("PICKING", [
          { pick_status: "PICKED", picked_qty: "2" },
          currentDetail.items[1] ?? {},
        ]);
        return new Response(JSON.stringify(currentDetail), { status: 200 });
      }
      if (url.startsWith("/api/catalogue/products?") && method === "GET") {
        return new Response(
          JSON.stringify({
            items: [
              {
                id: SUB_PROD_ID,
                sku: "LEMONADE-6",
                name: "Cloudy Lemonade 6-Pack",
                unit_price_incl_vat: "5.50",
                pricing_unit: "UNIT",
                unit_display_label: "6-Pack",
                in_stock: true,
              },
            ],
          }),
          { status: 200 },
        );
      }
      if (
        url === `/api/admin/orders/${ORDER_ID}/items/${ITEM_2_ID}/substitute` &&
        method === "POST"
      ) {
        currentDetail = makeDetail("PICKING", [
          { pick_status: "PICKED", picked_qty: "2" },
          {
            pick_status: "SUBSTITUTED",
            picked_qty: "1",
            substitution: {
              id: "dddddddd-dddd-dddd-dddd-dddddddddddd",
              order_item_id: ITEM_2_ID,
              original_product_id: PROD_2_ID,
              substitute_product_id: SUB_PROD_ID,
              substitute_name_snapshot: "Cloudy Lemonade 6-Pack",
              original_unit_price: "6.50",
              substitute_unit_price: "5.50",
              refund_delta_eur: "1.00",
              picker_user_id: PICKER_USER.id,
              created_at: "2026-12-07T09:10:00Z",
            },
          },
        ]);
        return new Response(JSON.stringify(currentDetail), { status: 200 });
      }
      return new Response("Not found", { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AdminOrdersWorkspace user={PICKER_USER} />);

    expect(await screen.findByText("Whole Milk 1L")).toBeInTheDocument();
    // Picker cannot cancel orders
    expect(screen.queryByRole("button", { name: /cancel order/i })).not.toBeInTheDocument();

    // Search filter passes q query parameter
    await user.type(screen.getByLabelText(/search order number/i), "1001");
    await user.click(screen.getByRole("button", { name: /^filter$/i }));
    await waitFor(() => {
      expect(
        fetchMock.mock.calls.some(([url]) => String(url).includes("q=1001")),
      ).toBe(true);
    });

    // Start picking
    await user.click(screen.getByRole("button", { name: /start picking/i }));
    expect(await screen.findByRole("status")).toHaveTextContent(/moved to picking/i);

    // Pick full on Whole Milk row
    const milkRow = screen.getByText("Whole Milk 1L").closest("tr")!;
    await user.click(within(milkRow).getByRole("button", { name: /pick full/i }));
    expect(await screen.findByRole("status")).toHaveTextContent(/recorded picked quantity/i);

    // Substitute Ginger Beer (ALLOW_SIMILAR)
    const gingerRow = screen.getByText("Ginger Beer 6-Pack").closest("tr")!;
    await user.click(within(gingerRow).getByRole("button", { name: /substitute/i }));
    await screen.findByText(/Cloudy Lemonade 6-Pack/);
    await user.click(screen.getByRole("button", { name: /apply substitute/i }));
    expect(await screen.findByRole("status")).toHaveTextContent(/applied substitute/i);

    // Pack order once all items resolved
    await user.click(screen.getByRole("button", { name: /mark packed/i }));
    expect(await screen.findByRole("status")).toHaveTextContent(/moved to packed/i);
  });

  it("exposes Cancel Order to STORE_MANAGER and submits cancellation reason", async () => {
    const user = userEvent.setup();
    let detail = makeDetail("CONFIRMED");

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.startsWith("/api/admin/orders?") && method === "GET") {
        return new Response(
          JSON.stringify({ items: [makeSummary(detail.status)], total: 1, limit: 20, offset: 0 }),
          { status: 200 },
        );
      }
      if (url === `/api/admin/orders/${ORDER_ID}` && method === "GET") {
        return new Response(JSON.stringify(detail), { status: 200 });
      }
      if (url === `/api/admin/orders/${ORDER_ID}/status` && method === "PATCH") {
        detail = { ...detail, status: "CANCELLED" };
        return new Response(JSON.stringify(detail), { status: 200 });
      }
      return new Response("Not found", { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AdminOrdersWorkspace user={MANAGER_USER} />);

    const cancelTrigger = await screen.findByRole("button", { name: /^cancel order$/i });
    await user.click(cancelTrigger);
    await user.clear(screen.getByLabelText(/cancellation reason/i));
    await user.type(screen.getByLabelText(/cancellation reason/i), "Customer called to cancel");
    await user.click(screen.getByRole("button", { name: /confirm cancel/i }));

    expect(await screen.findByRole("status")).toHaveTextContent(/moved to cancelled/i);
  });
});
