import { describe, expect, it, vi } from "vitest";
import { DEFAULT_REFRESH_TTL_SECONDS, sealSessionCookie } from "@/lib/auth/session";
import {
  handleCheckoutConfigGet,
  handleCheckoutConfirmPost,
  handleCheckoutPreviewPost,
} from "@/lib/checkout/bff-handlers";
import {
  handleOrderCancelPost,
  handleOrderDetailGet,
  handleOrderSimulatePaymentPost,
  handleOrderSyncPaymentPost,
  handleOrdersListGet,
} from "@/lib/orders/bff-handlers";

const SLOT_ID = "11111111-1111-4111-8111-111111111111";
const ADDRESS_ID = "22222222-2222-4222-8222-222222222222";
const ORDER_ID = "44444444-4444-4444-8444-444444444444";
const CUSTOMER_ID = "77777777-7777-4777-8777-777777777777";

function makeJsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const SAMPLE_ORDER_DETAIL = {
  id: ORDER_ID,
  order_number: "ORD-1001",
  customer_id: CUSTOMER_ID,
  slot_id: SLOT_ID,
  fulfilment_type: "DELIVERY",
  status: "CONFIRMED",
  subtotal_incl_vat: "24.00",
  discount_amount: "0.00",
  delivery_fee_incl_vat: "4.50",
  delivery_fee_vat: "0.84",
  deposit_total: "0.00",
  vat_total: "0.84",
  total_amount: "28.50",
  item_count: 1,
  version: 2,
  slot: null,
  created_at: "2026-12-05T08:00:00Z",
  updated_at: "2026-12-05T08:01:00Z",
  promotion_id: null,
  customer_notes: null,
  items: [],
  delivery_fulfilment: null,
  collection_fulfilment: null,
  status_history: [],
  payment: {
    id: "55555555-5555-4555-8555-555555555555",
    stripe_payment_intent_id: "pi_sim_123",
    status: "SUCCEEDED",
    amount_authorized: "28.50",
    amount_captured: "28.50",
    amount_refunded: "0.00",
    currency: "EUR",
    refunds: [],
  },
};

describe("checkout and orders BFF handlers", () => {
  const nowSec = 1_700_000_000;
  const validCookie = sealSessionCookie({
    at: "cust-at",
    rt: "cust-rt",
    exp: nowSec + 600,
    rexp: nowSec + DEFAULT_REFRESH_TTL_SECONDS,
  });

  it("enforces customer session and CSRF on checkout and order endpoints", async () => {
    expect((await handleCheckoutConfigGet(undefined, { isProduction: false })).status).toBe(401);
    expect(
      (
        await handleOrdersListGet(new Request("http://localhost:3000/api/orders"), undefined, {
          isProduction: false,
        })
      ).status,
    ).toBe(401);

    const csrfConfirm = await handleCheckoutConfirmPost(
      new Request("http://localhost:3000/api/checkout/confirm", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "https://evil.example",
          "Idempotency-Key": "idem-1",
        },
        body: JSON.stringify({ fulfilment_type: "COLLECTION", slot_id: SLOT_ID }),
      }),
      validCookie,
      { isProduction: false, nowMs: nowSec * 1000 },
    );
    expect(csrfConfirm.status).toBe(403);

    const csrfSync = await handleOrderSyncPaymentPost(
      new Request(`http://localhost:3000/api/orders/${ORDER_ID}/sync-payment`, {
        method: "POST",
        headers: { Origin: "https://evil.example" },
      }),
      ORDER_ID,
      validCookie,
      { isProduction: false, nowMs: nowSec * 1000 },
    );
    expect(csrfSync.status).toBe(403);
  });

  it("validates checkout config, preview, and confirm with Idempotency-Key", async () => {
    const missingIdem = await handleCheckoutConfirmPost(
      new Request("http://localhost:3000/api/checkout/confirm", {
        method: "POST",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({ fulfilment_type: "COLLECTION", slot_id: SLOT_ID }),
      }),
      validCookie,
      { isProduction: false, nowMs: nowSec * 1000 },
    );
    expect(missingIdem.status).toBe(422);

    const missingDeliveryAddr = await handleCheckoutPreviewPost(
      new Request("http://localhost:3000/api/checkout/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({ fulfilment_type: "DELIVERY", slot_id: SLOT_ID }),
      }),
      validCookie,
      { isProduction: false, nowMs: nowSec * 1000 },
    );
    expect(missingDeliveryAddr.status).toBe(422);

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        makeJsonResponse({
          payment_mode: "STRIPE",
          stripe_publishable_key: "pk_test_123",
          local_simulation_enabled: false,
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({
          fulfilment_type: "DELIVERY",
          slot_id: SLOT_ID,
          address_id: ADDRESS_ID,
          normalized_eircode: "D02 X285",
          promo_code: null,
          items: [],
          vat_buckets: [],
          subtotal_incl_vat: "24.00",
          discount_amount: "0.00",
          delivery_fee_incl_vat: "4.50",
          delivery_fee_vat: "0.84",
          deposit_total: "0.00",
          vat_total: "0.84",
          total_amount: "28.50",
          tax_config_confirmed: true,
          min_order_eur: "15.00",
          meets_min_order: true,
          free_delivery_applied: false,
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse(
          {
            order_id: ORDER_ID,
            order_number: "ORD-1001",
            status: "PENDING_PAYMENT",
            fulfilment_type: "DELIVERY",
            slot_id: SLOT_ID,
            address_id: ADDRESS_ID,
            normalized_eircode: "D02 X285",
            pickup_code: null,
            promo_code: null,
            subtotal_incl_vat: "24.00",
            discount_amount: "0.00",
            delivery_fee_incl_vat: "4.50",
            delivery_fee_vat: "0.84",
            deposit_total: "0.00",
            vat_total: "0.84",
            total_amount: "28.50",
            payment_intent_id: "pi_test_123",
            client_secret: "pi_test_123_secret",
            payment_status: "REQUIRES_PAYMENT",
            reservation_expires_at: "2026-12-05T08:15:00Z",
            created_at: "2026-12-05T08:00:00Z",
          },
          201,
        ),
      );

    const deps = {
      apiBaseUrl: "http://api.test",
      fetch: fetchMock,
      isProduction: false,
      nowMs: nowSec * 1000,
    };

    const cfgResp = await handleCheckoutConfigGet(validCookie, deps);
    expect(cfgResp.status).toBe(200);
    expect((await cfgResp.json()) as { payment_mode: string }).toMatchObject({
      payment_mode: "STRIPE",
    });

    const previewResp = await handleCheckoutPreviewPost(
      new Request("http://localhost:3000/api/checkout/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({
          fulfilment_type: "DELIVERY",
          slot_id: SLOT_ID,
          address_id: ADDRESS_ID,
        }),
      }),
      validCookie,
      deps,
    );
    expect(previewResp.status).toBe(200);

    const confirmResp = await handleCheckoutConfirmPost(
      new Request("http://localhost:3000/api/checkout/confirm", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "http://localhost:3000",
          "Idempotency-Key": "checkout-key-1",
        },
        body: JSON.stringify({
          fulfilment_type: "DELIVERY",
          slot_id: SLOT_ID,
          address_id: ADDRESS_ID,
        }),
      }),
      validCookie,
      deps,
    );
    expect(confirmResp.status).toBe(201);
    const confirmText = await confirmResp.text();
    expect(confirmText).not.toContain("cust-at");
    const confirmReq = fetchMock.mock.calls[2]?.[0] as Request;
    expect(confirmReq.headers.get("Idempotency-Key")).toBe("checkout-key-1");
    expect(confirmReq.headers.get("Authorization")).toBe("Bearer cust-at");
  });

  it("handles order list, detail, cancel, and sync-payment cleanly without exposing tokens", async () => {
    const badOrder = await handleOrderDetailGet("bad-id", validCookie, {
      isProduction: false,
      nowMs: nowSec * 1000,
    });
    expect(badOrder.status).toBe(400);

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        makeJsonResponse({ items: [], total: 0, limit: 10, offset: 20 }),
      )
      .mockResolvedValueOnce(makeJsonResponse(SAMPLE_ORDER_DETAIL))
      .mockResolvedValueOnce(
        makeJsonResponse({ ...SAMPLE_ORDER_DETAIL, status: "CANCELLED" }),
      )
      .mockResolvedValueOnce(makeJsonResponse(SAMPLE_ORDER_DETAIL));

    const deps = {
      apiBaseUrl: "http://api.test",
      fetch: fetchMock,
      isProduction: false,
      nowMs: nowSec * 1000,
    };

    const listResp = await handleOrdersListGet(
      new Request("http://localhost:3000/api/orders?limit=10&offset=20"),
      validCookie,
      deps,
    );
    expect(listResp.status).toBe(200);
    const listUrl = new URL((fetchMock.mock.calls[0]?.[0] as Request).url);
    expect(listUrl.searchParams.get("limit")).toBe("10");
    expect(listUrl.searchParams.get("offset")).toBe("20");

    const detailResp = await handleOrderDetailGet(ORDER_ID, validCookie, deps);
    expect(detailResp.status).toBe(200);
    expect((await detailResp.text())).not.toContain("cust-at");

    const cancelResp = await handleOrderCancelPost(
      new Request(`http://localhost:3000/api/orders/${ORDER_ID}/cancel`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({ reason: "Changed mind" }),
      }),
      ORDER_ID,
      validCookie,
      deps,
    );
    expect(cancelResp.status).toBe(200);
    const cancelReq = fetchMock.mock.calls[2]?.[0] as Request;
    expect(await cancelReq.json()).toEqual({ reason: "Changed mind" });

    // Even if a client tries to forge status/amount on sync-payment, BFF forwards no body
    const syncResp = await handleOrderSyncPaymentPost(
      new Request(`http://localhost:3000/api/orders/${ORDER_ID}/sync-payment`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({ status: "CONFIRMED", amount: "0.01" }),
      }),
      ORDER_ID,
      validCookie,
      deps,
    );
    expect(syncResp.status).toBe(200);
    const syncReq = fetchMock.mock.calls[3]?.[0] as Request;
    expect(syncReq.url).toBe(`http://api.test/api/v1/orders/${ORDER_ID}/sync-payment`);
    expect(await syncReq.text()).toBe("");
  });

  it("exposes local payment simulation only when checkout config explicitly enables it", async () => {
    const disabledFetch = vi.fn().mockResolvedValueOnce(
      makeJsonResponse({
        payment_mode: "STRIPE",
        stripe_publishable_key: "pk_test_123",
        local_simulation_enabled: false,
      }),
    );

    const blockedResp = await handleOrderSimulatePaymentPost(
      new Request(`http://localhost:3000/api/orders/${ORDER_ID}/simulate-payment`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({ outcome: "succeeded" }),
      }),
      ORDER_ID,
      validCookie,
      {
        apiBaseUrl: "http://api.test",
        fetch: disabledFetch,
        isProduction: false,
        nowMs: nowSec * 1000,
      },
    );
    expect(blockedResp.status).toBe(404);
    expect((await blockedResp.json()) as { error: { code: string } }).toMatchObject({
      error: { code: "SIMULATION_DISABLED" },
    });
    // Must never invoke backend /simulate-payment when disabled by checkout config
    expect(disabledFetch).toHaveBeenCalledTimes(1);

    const enabledFetch = vi
      .fn()
      .mockResolvedValueOnce(
        makeJsonResponse({
          payment_mode: "LOCAL_SIMULATED",
          stripe_publishable_key: null,
          local_simulation_enabled: true,
        }),
      )
      .mockResolvedValueOnce(makeJsonResponse(SAMPLE_ORDER_DETAIL));

    const simResp = await handleOrderSimulatePaymentPost(
      new Request(`http://localhost:3000/api/orders/${ORDER_ID}/simulate-payment`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({ outcome: "succeeded" }),
      }),
      ORDER_ID,
      validCookie,
      {
        apiBaseUrl: "http://api.test",
        fetch: enabledFetch,
        isProduction: false,
        nowMs: nowSec * 1000,
      },
    );
    expect(simResp.status).toBe(200);
    expect(enabledFetch).toHaveBeenCalledTimes(2);
    const simReq = enabledFetch.mock.calls[1]?.[0] as Request;
    expect(simReq.url).toBe(`http://api.test/api/v1/orders/${ORDER_ID}/simulate-payment`);
    expect(await simReq.json()).toEqual({ outcome: "succeeded" });
  });
});
