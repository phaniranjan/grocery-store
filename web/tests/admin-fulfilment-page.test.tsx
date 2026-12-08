import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AdminFulfilmentWorkspace } from "@/components/admin/fulfilment/admin-fulfilment-workspace";
import type { AuthenticatedUser } from "@/lib/auth/roles";
import type {
  CollectionQueueItemResponse,
  DeliveryManifestItemResponse,
  OrderDetailResponse,
  SlotResponse,
} from "@/lib/ops/types";

const mockRouter = {
  push: vi.fn(),
  replace: vi.fn(),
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

const DELIV_ORDER_ID = "33333333-3333-3333-3333-333333333333";
const COLL_ORDER_ID = "44444444-4444-4444-4444-444444444444";
const SLOT_ID = "55555555-5555-5555-5555-555555555555";

const FIRST_SLOT: SlotResponse = {
  id: SLOT_ID,
  slot_type: "DELIVERY",
  slot_date: "2026-12-08",
  starts_at: "2026-12-08T10:00:00Z",
  ends_at: "2026-12-08T12:00:00Z",
  cutoff_at: "2026-12-08T08:00:00Z",
  max_orders: 10,
  reserved_count: 2,
  remaining_capacity: 8,
  is_blocked: false,
  is_open: true,
};

const SAMPLE_SLOTS: SlotResponse[] = [FIRST_SLOT];

function makeDeliveryOrderDetailResponse(
  item: DeliveryManifestItemResponse,
): OrderDetailResponse {
  return {
    id: item.order_id,
    order_number: item.order_number,
    customer_id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
    slot_id: item.slot_id,
    slot: item.slot,
    promotion_id: null,
    fulfilment_type: "DELIVERY",
    status: item.order_status,
    item_count: item.item_count,
    subtotal_incl_vat: item.total_amount,
    delivery_fee_incl_vat: "0.00",
    delivery_fee_vat: "0.00",
    deposit_total: "0.00",
    discount_amount: "0.00",
    loyalty_points_redeemed: 0,
    loyalty_discount_amount: "0.00",
    vat_total: "0.00",
    total_amount: item.total_amount,
    customer_notes: item.customer_notes,
    version: 2,
    created_at: item.order_created_at,
    updated_at: item.order_created_at,
    items: [],
    delivery_fulfilment: {
      recipient_name: item.recipient_name,
      phone: item.phone,
      line_1: item.line_1,
      line_2: item.line_2,
      city: item.city,
      county: item.county,
      eircode: item.eircode,
      delivery_notes: item.delivery_notes,
      status: item.delivery_status,
      driver_name: item.driver_name,
      dispatched_at: item.dispatched_at,
      delivered_at: item.delivered_at,
      pii_masked_at: null,
      attempts: [],
    },
    collection_fulfilment: null,
    payment: null,
    status_history: [],
  };
}

function makeCollectionOrderDetailResponse(
  item: CollectionQueueItemResponse,
): OrderDetailResponse {
  return {
    id: item.order_id,
    order_number: item.order_number,
    customer_id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
    slot_id: item.slot_id,
    slot: item.slot,
    promotion_id: null,
    fulfilment_type: "COLLECTION",
    status: item.order_status,
    item_count: item.item_count,
    subtotal_incl_vat: item.total_amount,
    delivery_fee_incl_vat: "0.00",
    delivery_fee_vat: "0.00",
    deposit_total: "0.00",
    discount_amount: "0.00",
    loyalty_points_redeemed: 0,
    loyalty_discount_amount: "0.00",
    vat_total: "0.00",
    total_amount: item.total_amount,
    customer_notes: item.customer_notes,
    version: 2,
    created_at: item.order_created_at,
    updated_at: item.order_created_at,
    items: [],
    delivery_fulfilment: null,
    collection_fulfilment: {
      staging_zone: item.staging_zone,
      status: item.collection_status,
      ready_at: item.ready_at,
      collected_at: item.collected_at,
      verified_by_user_id: item.verified_by_user_id,
    },
    payment: null,
    status_history: [],
  };
}

describe("AdminFulfilmentWorkspace", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("allows PICKER_STAFF to dispatch deliveries, mark ready/handover collections, and view slots read-only", async () => {
    const user = userEvent.setup();

    let deliveryItem: DeliveryManifestItemResponse = {
      order_id: DELIV_ORDER_ID,
      order_number: "ORD-DELIV-1",
      order_status: "PACKED",
      delivery_status: "PENDING",
      slot_id: SLOT_ID,
      slot: FIRST_SLOT,
      recipient_name: "Ciara O'Brien",
      phone: "+353871234567",
      line_1: "14 Grafton Street",
      line_2: null,
      city: "Dublin",
      county: "Dublin",
      eircode: "D02XY00",
      delivery_notes: null,
      customer_notes: null,
      driver_name: null,
      attempt_count: 0,
      dispatched_at: null,
      delivered_at: null,
      item_count: 3,
      total_amount: "24.50",
      order_created_at: "2026-12-07T09:00:00Z",
    };

    let collectionItem: CollectionQueueItemResponse = {
      order_id: COLL_ORDER_ID,
      order_number: "ORD-COLL-1",
      order_status: "PACKED",
      collection_status: "STAGING",
      slot_id: SLOT_ID,
      slot: { ...FIRST_SLOT, slot_type: "COLLECTION" },
      staging_zone: null,
      ready_at: null,
      collected_at: null,
      verified_by_user_id: null,
      customer_name: "Liam Byrne",
      customer_phone: "+353877654321",
      customer_notes: null,
      item_count: 2,
      total_amount: "14.00",
      order_created_at: "2026-12-07T09:10:00Z",
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";

      if (url.startsWith("/api/admin/fulfilment/slots") && method === "GET") {
        return new Response(JSON.stringify({ items: SAMPLE_SLOTS, total: 1 }), { status: 200 });
      }
      if (url.startsWith("/api/admin/fulfilment/deliveries?") && method === "GET") {
        return new Response(
          JSON.stringify({ items: [deliveryItem], total: 1, limit: 50, offset: 0 }),
          { status: 200 },
        );
      }
      if (url === `/api/admin/fulfilment/deliveries/${DELIV_ORDER_ID}/dispatch` && method === "PATCH") {
        deliveryItem = {
          ...deliveryItem,
          order_status: "OUT_FOR_DELIVERY",
          delivery_status: "OUT_FOR_DELIVERY",
          driver_name: "Sean Driver",
          attempt_count: 1,
        };
        return new Response(
          JSON.stringify(makeDeliveryOrderDetailResponse(deliveryItem)),
          { status: 200 },
        );
      }
      if (url === `/api/admin/fulfilment/deliveries/${DELIV_ORDER_ID}/complete` && method === "PATCH") {
        deliveryItem = {
          ...deliveryItem,
          order_status: "DELIVERED",
          delivery_status: "DELIVERED",
        };
        return new Response(
          JSON.stringify(makeDeliveryOrderDetailResponse(deliveryItem)),
          { status: 200 },
        );
      }
      if (url.startsWith("/api/admin/fulfilment/collections?") && method === "GET") {
        return new Response(
          JSON.stringify({ items: [collectionItem], total: 1, limit: 50, offset: 0 }),
          { status: 200 },
        );
      }
      if (url === `/api/admin/fulfilment/collections/${COLL_ORDER_ID}/ready` && method === "PATCH") {
        collectionItem = {
          ...collectionItem,
          order_status: "READY_FOR_COLLECTION",
          collection_status: "READY",
          staging_zone: "Chilled-B1",
        };
        return new Response(
          JSON.stringify(makeCollectionOrderDetailResponse(collectionItem)),
          { status: 200 },
        );
      }
      if (url === `/api/admin/fulfilment/collections/${COLL_ORDER_ID}/collect` && method === "POST") {
        const body = JSON.parse(String(init?.body ?? "{}")) as { pickup_code?: string };
        if (body.pickup_code?.toUpperCase() !== "PICK99") {
          return new Response(
            JSON.stringify({
              error: {
                code: "INVALID_PICKUP_CODE",
                message: "Customer pickup code does not match.",
              },
            }),
            { status: 422 },
          );
        }
        collectionItem = {
          ...collectionItem,
          order_status: "COLLECTED",
          collection_status: "COLLECTED",
        };
        return new Response(
          JSON.stringify(makeCollectionOrderDetailResponse(collectionItem)),
          { status: 200 },
        );
      }
      return new Response("Not found", { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AdminFulfilmentWorkspace user={PICKER_USER} />);

    // 1. Dispatch & Deliver
    expect(await screen.findByText("ORD-DELIV-1")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /dispatch driver/i }));
    await user.type(screen.getByLabelText(/driver name/i), "Sean Driver");
    await user.click(screen.getByRole("button", { name: /confirm dispatch/i }));
    expect(await screen.findByRole("status")).toHaveTextContent(/dispatched ord-deliv-1/i);

    await user.click(screen.getByRole("button", { name: /mark delivered/i }));
    expect(await screen.findByRole("status")).toHaveTextContent(/marked ord-deliv-1 as delivered/i);

    // 2. Click & Collect: Ready + Negative/Positive Handover (code never shown to staff UI)
    await user.click(screen.getByRole("tab", { name: /click & collect/i }));
    expect(await screen.findByText("ORD-COLL-1")).toBeInTheDocument();
    expect(screen.queryByText(/PICK99/i)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /mark ready/i }));
    await user.type(screen.getByLabelText(/staging zone/i), "Chilled-B1");
    await user.click(screen.getByRole("button", { name: /confirm ready/i }));
    expect(await screen.findByRole("status")).toHaveTextContent(/ready for pickup/i);

    await user.click(screen.getByRole("button", { name: /^complete handover$/i }));
    const codeInput = screen.getByLabelText(/verify customer pickup code/i);
    await user.type(codeInput, "WRNG99");
    await user.click(screen.getByRole("button", { name: /verify & handover/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/pickup code does not match/i);

    await user.clear(codeInput);
    await user.type(codeInput, "PICK99");
    await user.click(screen.getByRole("button", { name: /verify & handover/i }));
    expect(await screen.findByRole("status")).toHaveTextContent(/handover completed/i);

    // 3. Scheduled Slots is read-only for PICKER_STAFF
    await user.click(screen.getByRole("tab", { name: /scheduled slots/i }));
    expect(await screen.findByText(/read-only schedule/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /generate slots/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^block$/i })).not.toBeInTheDocument();
  });

  it("allows STORE_MANAGER to block/unblock scheduled slots", async () => {
    const user = userEvent.setup();
    let currentSlots = [...SAMPLE_SLOTS];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";

      if (url.startsWith("/api/admin/fulfilment/slots") && method === "GET") {
        return new Response(JSON.stringify({ items: currentSlots, total: currentSlots.length }), {
          status: 200,
        });
      }
      if (url.startsWith("/api/admin/fulfilment/deliveries?") && method === "GET") {
        return new Response(JSON.stringify({ items: [], total: 0, limit: 50, offset: 0 }), {
          status: 200,
        });
      }
      if (url === `/api/admin/fulfilment/slots/${SLOT_ID}` && method === "PATCH") {
        currentSlots = [{ ...FIRST_SLOT, is_blocked: true, is_open: false }];
        return new Response(JSON.stringify(currentSlots[0]), { status: 200 });
      }
      return new Response("Not found", { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AdminFulfilmentWorkspace user={MANAGER_USER} initialTab="slots" />);

    const blockBtn = await screen.findByRole("button", { name: /^block$/i });
    expect(screen.getByRole("button", { name: /generate slots/i })).toBeInTheDocument();
    await user.click(blockBtn);

    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent(/blocked slot/i);
    });
  });
});
