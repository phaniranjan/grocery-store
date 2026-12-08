import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { OrderReturnsRefundsPanel } from "@/components/storefront/order-returns-refunds-panel";
import type { OrderDetailResponse } from "@/lib/orders/types";
import type {
  RefundRequestResponse,
  ReturnResponse,
} from "@/lib/returns-refunds/types";

const ORDER_ID = "11111111-1111-1111-1111-111111111111";
const ITEM_ID = "22222222-2222-2222-2222-222222222222";
const REQ_ID = "33333333-3333-3333-3333-333333333333";

function makeOrder(): OrderDetailResponse {
  return {
    id: ORDER_ID,
    order_number: "ORD-20261207-3001",
    customer_id: "44444444-4444-4444-4444-444444444444",
    slot_id: "55555555-5555-5555-5555-555555555555",
    fulfilment_type: "DELIVERY",
    status: "DELIVERED",
    subtotal_incl_vat: "10.00",
    discount_amount: "0.00",
    loyalty_points_redeemed: 0,
    loyalty_discount_amount: "0.00",
    delivery_fee_incl_vat: "3.00",
    delivery_fee_vat: "0.56",
    deposit_total: "0.00",
    vat_total: "1.20",
    total_amount: "13.00",
    item_count: 1,
    version: 3,
    slot: null,
    created_at: "2026-12-07T09:00:00Z",
    updated_at: "2026-12-07T12:00:00Z",
    promotion_id: null,
    customer_notes: null,
    items: [
      {
        id: ITEM_ID,
        product_id: "66666666-6666-6666-6666-666666666666",
        product_name_snapshot: "Organic Milk 1L",
        sku_snapshot: "MILK-ORG",
        tax_category_code_snapshot: "ZERO",
        pricing_unit: "UNIT",
        ordered_qty: "2.000",
        picked_qty: "2.000",
        actual_weight_grams: null,
        unit_price_incl_vat: "2.50",
        discount_allocated: "0.00",
        vat_rate: "0.0000",
        vat_amount: "0.00",
        deposit_amount: "0.00",
        line_total: "5.00",
        substitution_pref: "ALLOW_SIMILAR",
        pick_status: "PICKED",
        substitution: null,
      },
    ],
    delivery_fulfilment: null,
    collection_fulfilment: null,
    status_history: [],
    payment: null,
  };
}

describe("OrderReturnsRefundsPanel", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("allows customer to submit refund request without physical return, then submit separate physical return", async () => {
    const user = userEvent.setup();
    const createdReq: RefundRequestResponse = {
      id: REQ_ID,
      request_number: "RFR-20261207-9001",
      order_id: ORDER_ID,
      order_number: "ORD-20261207-3001",
      customer_id: "44444444-4444-4444-4444-444444444444",
      requested_by_user_id: "77777777-7777-7777-7777-777777777777",
      status: "REQUESTED",
      reason_code: "DAMAGED_OR_SPOILED",
      reason: "Spoiled carton",
      requires_return: false,
      requested_amount: "2.50",
      approved_amount: null,
      refund_id: null,
      approval_idempotency_key: null,
      refund: null,
      linked_returns: [],
      reviewed_by_user_id: null,
      reviewed_at: null,
      approved_by_user_id: null,
      approved_at: null,
      rejected_by_user_id: null,
      rejected_at: null,
      cancelled_by_user_id: null,
      cancelled_at: null,
      resolution_note: null,
      version: 1,
      created_at: "2026-12-07T14:00:00Z",
      updated_at: "2026-12-07T14:00:00Z",
      items: [],
    };
    const createdRet: ReturnResponse = {
      id: "88888888-8888-8888-8888-888888888888",
      return_number: "RET-20261207-9002",
      order_id: ORDER_ID,
      order_number: "ORD-20261207-3001",
      customer_id: "44444444-4444-4444-4444-444444444444",
      refund_request_id: null,
      requested_by_user_id: "77777777-7777-7777-7777-777777777777",
      return_method: "IN_STORE_DROP_OFF",
      status: "REQUESTED",
      reason: "Returning unopened spare",
      authorized_by_user_id: null,
      authorized_at: null,
      received_by_user_id: null,
      received_at: null,
      inspected_by_user_id: null,
      inspected_at: null,
      rejected_by_user_id: null,
      rejected_at: null,
      cancelled_by_user_id: null,
      cancelled_at: null,
      notes: null,
      inspection_notes: null,
      version: 1,
      created_at: "2026-12-07T14:05:00Z",
      updated_at: "2026-12-07T14:05:00Z",
      items: [],
    };

    const fetchMock = vi.fn<typeof fetch>(async (input, init) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
      if (url === `/api/orders/${ORDER_ID}/refund-requests` && init?.method === "POST") {
        return new Response(JSON.stringify(createdReq), { status: 201 });
      }
      if (url === `/api/orders/${ORDER_ID}/refund-requests`) {
        return new Response(JSON.stringify({ items: [], total: 0, limit: 100, offset: 0 }), {
          status: 200,
        });
      }
      if (url === `/api/orders/${ORDER_ID}/returns` && init?.method === "POST") {
        return new Response(JSON.stringify(createdRet), { status: 201 });
      }
      if (url === `/api/orders/${ORDER_ID}/returns`) {
        return new Response(JSON.stringify({ items: [], total: 0, limit: 100, offset: 0 }), {
          status: 200,
        });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<OrderReturnsRefundsPanel order={makeOrder()} />);

    await user.click(screen.getByRole("button", { name: /^request refund$/i }));
    await user.type(screen.getByLabelText("Requested refund (EUR)"), "2.50");
    await user.type(screen.getByLabelText("Details"), "Spoiled carton");
    await user.click(screen.getByRole("button", { name: /submit refund request/i }));

    await waitFor(() => {
      expect(screen.getByText(/refund request rfr-20261207-9001 submitted/i)).toBeInTheDocument();
    });

    await user.click(screen.getByRole("button", { name: /^request return$/i }));
    await user.type(screen.getByLabelText("Return reason"), "Returning unopened spare");
    await user.click(screen.getByRole("button", { name: /submit return request/i }));

    await waitFor(() => {
      expect(screen.getByText(/return request ret-20261207-9002 submitted/i)).toBeInTheDocument();
    });
  });
});
