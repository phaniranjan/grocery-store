import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AdminRefundsWorkspace } from "@/components/admin/refunds/admin-refunds-workspace";
import type { AuthenticatedUser } from "@/lib/auth/roles";
import type {
  AdminRefundLedgerListResponse,
  RefundRequestListResponse,
  RefundRequestResponse,
  ReturnListResponse,
  ReturnResponse,
} from "@/lib/returns-refunds/types";

vi.mock("next/navigation", () => ({
  useRouter: () => ({
    push: vi.fn(),
    replace: vi.fn(),
    refresh: vi.fn(),
  }),
}));

const MANAGER_USER: AuthenticatedUser = {
  id: "11111111-1111-1111-1111-111111111111",
  email: "manager@grocerystore.ie",
  role: "STORE_MANAGER",
  is_active: true,
  email_verified_at: null,
  created_at: "2026-12-01T10:00:00Z",
};

const ORDER_ID = "22222222-2222-2222-2222-222222222222";
const REQ_ID = "33333333-3333-3333-3333-333333333333";
const RET_ID = "44444444-4444-4444-4444-444444444444";
const RET_ITEM_ID = "55555555-5555-5555-5555-555555555555";

function makeRefundRequest(status: RefundRequestResponse["status"] = "REQUESTED"): RefundRequestResponse {
  return {
    id: REQ_ID,
    request_number: "RFR-20261207-1001",
    order_id: ORDER_ID,
    order_number: "ORD-20261207-1001",
    customer_id: "66666666-6666-6666-6666-666666666666",
    requested_by_user_id: "77777777-7777-7777-7777-777777777777",
    status,
    reason_code: "DAMAGED_OR_SPOILED",
    reason: "Leaking milk carton",
    requires_return: false,
    requested_amount: "4.50",
    approved_amount: status === "REFUNDED" ? "4.50" : null,
    refund_id: status === "REFUNDED" ? "88888888-8888-8888-8888-888888888888" : null,
    approval_idempotency_key: status === "REFUNDED" ? "idem-1" : null,
    refund:
      status === "REFUNDED"
        ? {
            id: "88888888-8888-8888-8888-888888888888",
            stripe_refund_id: "re_test_1",
            amount: "4.50",
            reason: "REFUND_REQUEST:RFR-20261207-1001",
            status: "SUCCEEDED",
            created_at: "2026-12-07T14:05:00Z",
          }
        : null,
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
}

function makeReturn(status: ReturnResponse["status"] = "RECEIVED"): ReturnResponse {
  return {
    id: RET_ID,
    return_number: "RET-20261207-2001",
    order_id: ORDER_ID,
    order_number: "ORD-20261207-1001",
    customer_id: "66666666-6666-6666-6666-666666666666",
    refund_request_id: null,
    requested_by_user_id: "77777777-7777-7777-7777-777777777777",
    return_method: "IN_STORE_DROP_OFF",
    status,
    reason: "Surplus tins",
    authorized_by_user_id: MANAGER_USER.id,
    authorized_at: "2026-12-07T14:00:00Z",
    received_by_user_id: MANAGER_USER.id,
    received_at: "2026-12-07T14:05:00Z",
    inspected_by_user_id: status === "INSPECTED" ? MANAGER_USER.id : null,
    inspected_at: status === "INSPECTED" ? "2026-12-07T14:10:00Z" : null,
    rejected_by_user_id: null,
    rejected_at: null,
    cancelled_by_user_id: null,
    cancelled_at: null,
    notes: null,
    inspection_notes: null,
    version: 1,
    created_at: "2026-12-07T13:55:00Z",
    updated_at: "2026-12-07T14:05:00Z",
    items: [
      {
        id: RET_ITEM_ID,
        order_item_id: "99999999-9999-9999-9999-999999999999",
        product_id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        sku_snapshot: "SOUP-400",
        product_name_snapshot: "Tomato Soup 400g",
        pricing_unit_snapshot: "UNIT",
        requested_qty: "2.000",
        received_qty: "2.000",
        restockable_qty: status === "INSPECTED" ? "1.000" : "0.000",
        damaged_qty: status === "INSPECTED" ? "1.000" : "0.000",
        disposed_qty: "0.000",
        inspection_note: null,
      },
    ],
  };
}

describe("AdminRefundsWorkspace", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("loads refund requests, approves payout, and inspects physical return into restockable vs damaged", async () => {
    const user = userEvent.setup();
    const rrInitial = makeRefundRequest("REQUESTED");
    const rrRefunded = makeRefundRequest("REFUNDED");
    const retReceived = makeReturn("RECEIVED");
    const retInspected = makeReturn("INSPECTED");
    const emptyLedger: AdminRefundLedgerListResponse = {
      items: [],
      total: 0,
      limit: 50,
      offset: 0,
    };

    const fetchMock = vi.fn<typeof fetch>(async (input, init) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
      if (url.startsWith("/api/admin/refund-requests?") && (!init || init.method === "GET")) {
        const body: RefundRequestListResponse = {
          items: [rrInitial],
          total: 1,
          limit: 50,
          offset: 0,
        };
        return new Response(JSON.stringify(body), { status: 200 });
      }
      if (url === `/api/admin/refund-requests/${REQ_ID}/approve`) {
        return new Response(JSON.stringify(rrRefunded), { status: 200 });
      }
      if (url.startsWith("/api/admin/returns?") && (!init || init.method === "GET")) {
        const body: ReturnListResponse = {
          items: [retReceived],
          total: 1,
          limit: 50,
          offset: 0,
        };
        return new Response(JSON.stringify(body), { status: 200 });
      }
      if (url === `/api/admin/returns/${RET_ID}/inspect`) {
        return new Response(JSON.stringify(retInspected), { status: 200 });
      }
      if (url.startsWith("/api/admin/refunds?")) {
        return new Response(JSON.stringify(emptyLedger), { status: 200 });
      }
      throw new Error(`Unexpected fetch URL: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AdminRefundsWorkspace user={MANAGER_USER} />);

    await waitFor(() => {
      expect(screen.getAllByText("RFR-20261207-1001").length).toBeGreaterThan(0);
    });

    await user.click(screen.getByRole("button", { name: /approve & issue refund/i }));
    await waitFor(() => {
      expect(screen.getByText(/approved and refunded rfr-20261207-1001/i)).toBeInTheDocument();
    });

    await user.click(screen.getByRole("tab", { name: /physical returns/i }));
    await waitFor(() => {
      expect(screen.getAllByText("RET-20261207-2001").length).toBeGreaterThan(0);
    });

    const restockInput = screen.getByLabelText("Restockable");
    const damagedInput = screen.getByLabelText("Damaged");
    await user.clear(restockInput);
    await user.type(restockInput, "1");
    await user.clear(damagedInput);
    await user.type(damagedInput, "1");

    await user.click(screen.getByRole("button", { name: /inspect & restock/i }));
    await waitFor(() => {
      expect(
        screen.getByText(/inspected ret-20261207-2001 and restocked approved items/i),
      ).toBeInTheDocument();
    });
  });
});
