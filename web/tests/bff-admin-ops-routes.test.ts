import { describe, expect, it, vi } from "vitest";
import { sealSessionCookie } from "@/lib/auth/session";
import {
  handleAdminOrderDetailGet,
  handleAdminOrderItemPickPost,
  handleAdminOrderItemSubstitutePost,
  handleAdminOrderStatusPatch,
  handleAdminOrdersListGet,
  handleAdminSlotCreatePost,
  handleAdminSlotUpdatePatch,
  handleAdminSlotsGeneratePost,
  handleAdminSlotsListGet,
  handleCollectionCollectPost,
  handleCollectionReadyPatch,
  handleCollectionsQueueGet,
  handleDeliveryCompletePatch,
  handleDeliveryDispatchPatch,
  handleDeliveryManifestGet,
} from "@/lib/ops/bff-handlers";

const TEST_KEYRING = {
  activeVersion: "v1",
  keys: { v1: "test-web-session-secret-at-least-32-chars!!" },
};

const NOW_MS = Date.UTC(2026, 11, 7, 12, 0, 0);
const NOW_SEC = Math.floor(NOW_MS / 1000);
const ORDER_ID = "11111111-1111-1111-1111-111111111111";
const ITEM_ID = "22222222-2222-2222-2222-222222222222";
const SLOT_ID = "33333333-3333-3333-3333-333333333333";
const SUB_ID = "44444444-4444-4444-4444-444444444444";

function makeCookie(
  role: "CUSTOMER" | "PICKER_STAFF" | "STORE_MANAGER" | "ADMIN" = "PICKER_STAFF",
): string {
  return sealSessionCookie(
    {
      at: "access-token-1",
      rt: "refresh-token-1",
      exp: NOW_SEC + 600,
      rexp: NOW_SEC + 86400,
      role,
    },
    { keyring: TEST_KEYRING },
  );
}

function getCalledUrl(call: [RequestInfo | URL, RequestInit?] | undefined): string {
  const input = call?.[0];
  if (input instanceof Request) {
    return input.url;
  }
  return String(input ?? "");
}

async function getCalledJsonBody(
  call: [RequestInfo | URL, RequestInit?] | undefined,
): Promise<unknown> {
  const input = call?.[0];
  if (input instanceof Request) {
    return input.clone().json();
  }
  return JSON.parse(String(call?.[1]?.body ?? "{}"));
}

describe("BFF admin ops (orders & fulfilment) handlers", () => {
  it("enforces authentication and rejects CUSTOMER role across ops read endpoints", async () => {
    const unauth = await handleAdminOrdersListGet(
      new Request("http://localhost:3000/api/admin/orders"),
      undefined,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS },
    );
    expect(unauth.status).toBe(401);

    const fetchMock = vi.fn<typeof fetch>();
    const customerResp = await handleAdminOrdersListGet(
      new Request("http://localhost:3000/api/admin/orders"),
      makeCookie("CUSTOMER"),
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
    );
    expect(customerResp.status).toBe(403);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("validates query params and forwards order search/status filters for PICKER_STAFF", async () => {
    const pickerCookie = makeCookie("PICKER_STAFF");
    const badStatus = await handleAdminOrdersListGet(
      new Request("http://localhost:3000/api/admin/orders?status=NOT_REAL"),
      pickerCookie,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS },
    );
    expect(badStatus.status).toBe(400);

    const badOrderId = await handleAdminOrderDetailGet("not-a-uuid", pickerCookie, {
      keyring: TEST_KEYRING,
      isProduction: false,
      nowMs: NOW_MS,
    });
    expect(badOrderId.status).toBe(400);

    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async () =>
      new Response(JSON.stringify({ items: [], total: 0, limit: 20, offset: 0 }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    const resp = await handleAdminOrdersListGet(
      new Request(
        `http://localhost:3000/api/admin/orders?q=ORD-101&status=CONFIRMED&fulfilment_type=DELIVERY&slot_id=${SLOT_ID}&limit=10&offset=5`,
      ),
      pickerCookie,
      {
        apiBaseUrl: "http://127.0.0.1:8000",
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
        fetch: fetchMock,
      },
    );
    expect(resp.status).toBe(200);
    const calledUrl = getCalledUrl(fetchMock.mock.calls[0]);
    expect(calledUrl).toContain("/api/v1/admin/orders");
    expect(calledUrl).toContain("q=ORD-101");
    expect(calledUrl).toContain("status=CONFIRMED");
    expect(calledUrl).toContain("fulfilment_type=DELIVERY");
    expect(calledUrl).toContain(`slot_id=${SLOT_ID}`);
  });

  it("enforces same-origin CSRF on mutations and proxies order picking & substitutions", async () => {
    const pickerCookie = makeCookie("PICKER_STAFF");

    const csrfRejected = await handleAdminOrderStatusPatch(
      new Request(`http://localhost:3000/api/admin/orders/${ORDER_ID}/status`, {
        method: "PATCH",
        headers: {
          "Content-Type": "application/json",
          Host: "localhost:3000",
          Origin: "https://evil.example",
        },
        body: JSON.stringify({ to_status: "PICKING" }),
      }),
      ORDER_ID,
      pickerCookie,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS },
    );
    expect(csrfRejected.status).toBe(403);

    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async () =>
      new Response(JSON.stringify({ id: ORDER_ID, status: "PICKING", items: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    const pickResp = await handleAdminOrderItemPickPost(
      new Request(`http://localhost:3000/api/admin/orders/${ORDER_ID}/items/${ITEM_ID}/pick`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Host: "localhost:3000",
          Origin: "http://localhost:3000",
        },
        body: JSON.stringify({
          action: "PICKED",
          picked_qty: "1.500",
          actual_weight_grams: 1500,
        }),
      }),
      ORDER_ID,
      ITEM_ID,
      pickerCookie,
      {
        apiBaseUrl: "http://127.0.0.1:8000",
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
        fetch: fetchMock,
      },
    );
    expect(pickResp.status).toBe(200);

    const subResp = await handleAdminOrderItemSubstitutePost(
      new Request(
        `http://localhost:3000/api/admin/orders/${ORDER_ID}/items/${ITEM_ID}/substitute`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Host: "localhost:3000",
            Origin: "http://localhost:3000",
          },
          body: JSON.stringify({
            substitute_product_id: SUB_ID,
            substitute_qty: "2",
            reason: "Shelf empty",
          }),
        },
      ),
      ORDER_ID,
      ITEM_ID,
      pickerCookie,
      {
        apiBaseUrl: "http://127.0.0.1:8000",
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
        fetch: fetchMock,
      },
    );
    expect(subResp.status).toBe(200);
    const subReqBody = await getCalledJsonBody(fetchMock.mock.calls[1]);
    expect(subReqBody).toEqual({
      substitute_product_id: SUB_ID,
      substitute_qty: "2",
      reason: "Shelf empty",
    });
  });

  it("validates delivery and collection payloads before forwarding", async () => {
    const pickerCookie = makeCookie("PICKER_STAFF");

    const missingDriver = await handleDeliveryDispatchPatch(
      new Request(`http://localhost:3000/api/admin/fulfilment/deliveries/${ORDER_ID}/dispatch`, {
        method: "PATCH",
        headers: {
          "Content-Type": "application/json",
          Host: "localhost:3000",
          Origin: "http://localhost:3000",
        },
        body: JSON.stringify({ driver_name: "   " }),
      }),
      ORDER_ID,
      pickerCookie,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS },
    );
    expect(missingDriver.status).toBe(422);

    const badOutcome = await handleDeliveryCompletePatch(
      new Request(`http://localhost:3000/api/admin/fulfilment/deliveries/${ORDER_ID}/complete`, {
        method: "PATCH",
        headers: {
          "Content-Type": "application/json",
          Host: "localhost:3000",
          Origin: "http://localhost:3000",
        },
        body: JSON.stringify({ outcome: "LOST" }),
      }),
      ORDER_ID,
      pickerCookie,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS },
    );
    expect(badOutcome.status).toBe(422);

    const missingZone = await handleCollectionReadyPatch(
      new Request(`http://localhost:3000/api/admin/fulfilment/collections/${ORDER_ID}/ready`, {
        method: "PATCH",
        headers: {
          "Content-Type": "application/json",
          Host: "localhost:3000",
          Origin: "http://localhost:3000",
        },
        body: JSON.stringify({ staging_zone: "" }),
      }),
      ORDER_ID,
      pickerCookie,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS },
    );
    expect(missingZone.status).toBe(422);

    const shortCode = await handleCollectionCollectPost(
      new Request(`http://localhost:3000/api/admin/fulfilment/collections/${ORDER_ID}/collect`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Host: "localhost:3000",
          Origin: "http://localhost:3000",
        },
        body: JSON.stringify({ pickup_code: "12" }),
      }),
      ORDER_ID,
      pickerCookie,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS },
    );
    expect(shortCode.status).toBe(422);

    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async () =>
      new Response(JSON.stringify({ items: [], total: 0, limit: 25, offset: 0 }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    const manifestResp = await handleDeliveryManifestGet(
      new Request("http://localhost:3000/api/admin/fulfilment/deliveries?delivery_status=OUT_FOR_DELIVERY"),
      pickerCookie,
      { apiBaseUrl: "http://127.0.0.1:8000", keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
    );
    expect(manifestResp.status).toBe(200);

    const collectionsFetchMock = vi.fn<typeof fetch>().mockImplementation(async () =>
      new Response(
        JSON.stringify({
          items: [
            {
              order_id: ORDER_ID,
              order_number: "ORD-COLL-1",
              order_status: "READY_FOR_COLLECTION",
              slot_id: SLOT_ID,
              slot: null,
              item_count: 1,
              total_amount: "12.00",
              customer_name: "Liam Byrne",
              customer_phone: "+353871234567",
              customer_notes: null,
              pickup_code: "AB12CD",
              staging_zone: "A1",
              collection_status: "READY",
              ready_at: null,
              collected_at: null,
              verified_by_user_id: null,
              order_created_at: "2026-12-07T09:00:00Z",
            },
          ],
          total: 1,
          limit: 25,
          offset: 0,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );

    const collectionsResp = await handleCollectionsQueueGet(
      new Request(
        "http://localhost:3000/api/admin/fulfilment/collections?collection_status=READY&pickup_code=AB12",
      ),
      pickerCookie,
      {
        apiBaseUrl: "http://127.0.0.1:8000",
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
        fetch: collectionsFetchMock,
      },
    );
    expect(collectionsResp.status).toBe(200);
    expect(getCalledUrl(collectionsFetchMock.mock.calls[0])).toContain("pickup_code=AB12");
    const collectionsJson = (await collectionsResp.json()) as {
      items: Array<Record<string, unknown>>;
    };
    expect(collectionsJson.items).toHaveLength(1);
    expect("pickup_code" in (collectionsJson.items[0] ?? {})).toBe(false);

    const orderWithSecretMock = vi.fn<typeof fetch>().mockImplementation(async () =>
      new Response(
        JSON.stringify({
          id: ORDER_ID,
          order_number: "ORD-COLL-1",
          status: "READY_FOR_COLLECTION",
          collection_fulfilment: {
            pickup_code: "AB12CD",
            staging_zone: "A1",
            status: "READY",
            ready_at: "2026-12-07T10:00:00Z",
            collected_at: null,
            verified_by_user_id: null,
          },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    const adminDetailResp = await handleAdminOrderDetailGet(ORDER_ID, pickerCookie, {
      apiBaseUrl: "http://127.0.0.1:8000",
      keyring: TEST_KEYRING,
      isProduction: false,
      nowMs: NOW_MS,
      fetch: orderWithSecretMock,
    });
    expect(adminDetailResp.status).toBe(200);
    const adminDetailJson = (await adminDetailResp.json()) as {
      collection_fulfilment?: Record<string, unknown> | null;
    };
    expect("pickup_code" in (adminDetailJson.collection_fulfilment ?? {})).toBe(false);
  });

  it("handles role-aware slot listing and restricts slot mutations to STORE_MANAGER+", async () => {
    const pickerCookie = makeCookie("PICKER_STAFF");
    const managerCookie = makeCookie("STORE_MANAGER");

    // 1. PICKER_STAFF falls back cleanly from 403 /api/v1/admin/slots -> 200 /api/v1/slots
    const pickerFetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({ error: { code: "INSUFFICIENT_PERMISSIONS", message: "Denied" } }),
          { status: 403, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({ items: [{ id: SLOT_ID, slot_type: "DELIVERY" }], total: 1, quote: null }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );

    const pickerSlots = await handleAdminSlotsListGet(
      new Request("http://localhost:3000/api/admin/fulfilment/slots?type=DELIVERY"),
      pickerCookie,
      {
        apiBaseUrl: "http://127.0.0.1:8000",
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
        fetch: pickerFetchMock,
      },
    );
    expect(pickerSlots.status).toBe(200);
    expect(await pickerSlots.json()).toEqual({
      items: [{ id: SLOT_ID, slot_type: "DELIVERY" }],
      total: 1,
    });
    expect(getCalledUrl(pickerFetchMock.mock.calls[1])).toContain("/api/v1/slots");

    // 2. Slot mutations return 403 for PICKER_STAFF without calling backend
    const noCallMock = vi.fn<typeof fetch>();
    for (const deniedResp of [
      await handleAdminSlotsGeneratePost(
        new Request("http://localhost:3000/api/admin/fulfilment/slots/generate", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Host: "localhost:3000",
            Origin: "http://localhost:3000",
          },
          body: JSON.stringify({ days: 3, templates: [] }),
        }),
        pickerCookie,
        { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: noCallMock },
      ),
      await handleAdminSlotCreatePost(
        new Request("http://localhost:3000/api/admin/fulfilment/slots", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Host: "localhost:3000",
            Origin: "http://localhost:3000",
          },
          body: JSON.stringify({ slot_type: "DELIVERY" }),
        }),
        pickerCookie,
        { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: noCallMock },
      ),
      await handleAdminSlotUpdatePatch(
        new Request(`http://localhost:3000/api/admin/fulfilment/slots/${SLOT_ID}`, {
          method: "PATCH",
          headers: {
            "Content-Type": "application/json",
            Host: "localhost:3000",
            Origin: "http://localhost:3000",
          },
          body: JSON.stringify({ is_blocked: true }),
        }),
        SLOT_ID,
        pickerCookie,
        { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: noCallMock },
      ),
    ]) {
      expect(deniedResp.status).toBe(403);
    }
    expect(noCallMock).not.toHaveBeenCalled();

    // 3. STORE_MANAGER can block/update slot capacity
    const managerFetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(JSON.stringify({ id: SLOT_ID, is_blocked: true, max_orders: 12 }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    const managerUpdate = await handleAdminSlotUpdatePatch(
      new Request(`http://localhost:3000/api/admin/fulfilment/slots/${SLOT_ID}`, {
        method: "PATCH",
        headers: {
          "Content-Type": "application/json",
          Host: "localhost:3000",
          Origin: "http://localhost:3000",
        },
        body: JSON.stringify({ is_blocked: true }),
      }),
      SLOT_ID,
      managerCookie,
      {
        apiBaseUrl: "http://127.0.0.1:8000",
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
        fetch: managerFetchMock,
      },
    );
    expect(managerUpdate.status).toBe(200);
  });
});
