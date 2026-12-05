import { describe, expect, it, vi } from "vitest";
import {
  DEFAULT_REFRESH_TTL_SECONDS,
  sealSessionCookie,
  unsealSessionCookie,
} from "@/lib/auth/session";
import {
  handleCheckoutConfigGet,
  handleCheckoutConfirmPost,
  handleCheckoutPreviewPost,
} from "@/lib/checkout/bff-handlers";
import {
  handleOrderCancelPost,
  handleOrderDetailGet,
  handleOrderPaymentSessionGet,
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

  it("rejects malformed Idempotency-Key values and forwards valid retries unchanged", async () => {
    const fetchMock = vi.fn();
    const deps = {
      apiBaseUrl: "http://api.test",
      fetch: fetchMock,
      isProduction: false,
      nowMs: nowSec * 1000,
    };

    const body = JSON.stringify({
      fulfilment_type: "COLLECTION",
      slot_id: SLOT_ID,
    });

    // Forged X-Forwarded-Host / X-Forwarded-Proto cannot bypass checkout confirm CSRF check
    const forgedCsrf = await handleCheckoutConfirmPost(
      new Request("https://shop.grocerystore.ie/api/checkout/confirm", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "https://evil.example",
          Host: "shop.grocerystore.ie",
          "X-Forwarded-Host": "evil.example",
          "X-Forwarded-Proto": "https",
          "Idempotency-Key": "valid-key-1",
        },
        body,
      }),
      validCookie,
      deps,
    );
    expect(forgedCsrf.status).toBe(403);

    // Whitespace-only header value -> 422 MISSING_IDEMPOTENCY_KEY
    const blankKeyResp = await handleCheckoutConfirmPost(
      new Request("http://localhost:3000/api/checkout/confirm", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "http://localhost:3000",
          "Idempotency-Key": "   ",
        },
        body,
      }),
      validCookie,
      deps,
    );
    expect(blankKeyResp.status).toBe(422);
    expect((await blankKeyResp.json()) as { error: { code: string } }).toMatchObject({
      error: { code: "MISSING_IDEMPOTENCY_KEY" },
    });

    // Control characters (\t in real Headers, and \r\n / NUL / DEL via header get spy) -> 422 INVALID_IDEMPOTENCY_KEY
    const tabKeyResp = await handleCheckoutConfirmPost(
      new Request("http://localhost:3000/api/checkout/confirm", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "http://localhost:3000",
          "Idempotency-Key": "key\twith-tab",
        },
        body,
      }),
      validCookie,
      deps,
    );
    expect(tabKeyResp.status).toBe(422);
    expect((await tabKeyResp.json()) as { error: { code: string } }).toMatchObject({
      error: { code: "INVALID_IDEMPOTENCY_KEY" },
    });

    for (const ctrlKey of ["bad\nkey", "bad\u0000key", "bad\u007fkey"]) {
      const ctrlReq = new Request("http://localhost:3000/api/checkout/confirm", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "http://localhost:3000",
        },
        body,
      });
      const origGet = ctrlReq.headers.get.bind(ctrlReq.headers);
      vi.spyOn(ctrlReq.headers, "get").mockImplementation((name: string) =>
        name.toLowerCase() === "idempotency-key" ? ctrlKey : origGet(name),
      );
      const resp = await handleCheckoutConfirmPost(ctrlReq, validCookie, deps);
      expect(resp.status).toBe(422);
      expect((await resp.json()) as { error: { code: string } }).toMatchObject({
        error: { code: "INVALID_IDEMPOTENCY_KEY" },
      });
    }

    // Over 128-character limit -> 422 INVALID_IDEMPOTENCY_KEY
    const tooLongKey = "k".repeat(129);
    const overLimitResp = await handleCheckoutConfirmPost(
      new Request("http://localhost:3000/api/checkout/confirm", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "http://localhost:3000",
          "Idempotency-Key": tooLongKey,
        },
        body,
      }),
      validCookie,
      deps,
    );
    expect(overLimitResp.status).toBe(422);
    expect((await overLimitResp.json()) as { error: { code: string } }).toMatchObject({
      error: { code: "INVALID_IDEMPOTENCY_KEY" },
    });
    expect(fetchMock).not.toHaveBeenCalled();

    // Valid 128-character key and retry forwarding preserve exact key unchanged
    const maxValidKey = `retry_${"aB9-_".repeat(24)}ok`; // 6 + 120 + 2 = 128 chars
    expect(maxValidKey.length).toBe(128);
    const confirmResponseBody = {
      order_id: ORDER_ID,
      order_number: "ORD-1001",
      status: "PENDING_PAYMENT",
      fulfilment_type: "COLLECTION",
      slot_id: SLOT_ID,
      address_id: null,
      normalized_eircode: null,
      pickup_code: "PICK123",
      promo_code: null,
      subtotal_incl_vat: "24.00",
      discount_amount: "0.00",
      delivery_fee_incl_vat: "0.00",
      delivery_fee_vat: "0.00",
      deposit_total: "0.00",
      vat_total: "0.84",
      total_amount: "24.00",
      payment_intent_id: "pi_test_123",
      client_secret: "pi_test_123_secret",
      payment_status: "REQUIRES_PAYMENT",
      reservation_expires_at: "2026-12-05T08:15:00Z",
      created_at: "2026-12-05T08:00:00Z",
    };
    fetchMock
      .mockResolvedValueOnce(makeJsonResponse(confirmResponseBody, 201))
      .mockResolvedValueOnce(makeJsonResponse(confirmResponseBody, 201));

    for (let attempt = 0; attempt < 2; attempt += 1) {
      const retryReq = new Request("http://localhost:3000/api/checkout/confirm", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "http://localhost:3000",
          "Idempotency-Key": maxValidKey,
        },
        body,
      });
      const resp = await handleCheckoutConfirmPost(retryReq, validCookie, deps);
      expect(resp.status).toBe(201);
    }

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect((fetchMock.mock.calls[0]?.[0] as Request).headers.get("Idempotency-Key")).toBe(
      maxValidKey,
    );
    expect((fetchMock.mock.calls[1]?.[0] as Request).headers.get("Idempotency-Key")).toBe(
      maxValidKey,
    );
  });

  it("coalesces concurrent expired customer session refreshes without token replay revocation or token leaks", async () => {
    const expiredCookie = sealSessionCookie({
      at: "cust-at-expired-secret",
      rt: "cust-rt-expired-secret",
      exp: nowSec - 15,
      rexp: nowSec + 86400,
    });

    const logSpy = vi.spyOn(console, "log").mockImplementation(() => {});
    const infoSpy = vi.spyOn(console, "info").mockImplementation(() => {});
    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
    const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    const debugSpy = vi.spyOn(console, "debug").mockImplementation(() => {});

    let refreshCount = 0;
    let revokedFamily = false;

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const req = input as Request;
      const pathname = new URL(req.url).pathname;

      if (pathname === "/api/v1/auth/refresh") {
        const body = (await req.json()) as { refresh_token?: string };
        refreshCount += 1;
        // Yield so concurrent request B overlaps while refresh A is in flight
        await Promise.resolve();
        if (refreshCount > 1 || body.refresh_token !== "cust-rt-expired-secret") {
          revokedFamily = true;
          return makeJsonResponse(
            {
              error: {
                code: "REFRESH_TOKEN_REVOKED",
                message: "Refresh token has been revoked.",
                request_id: "req-replay",
              },
            },
            401,
          );
        }
        return makeJsonResponse({
          access_token: "cust-at-rotated-secret",
          refresh_token: "cust-rt-rotated-secret",
          token_type: "bearer",
          expires_in: 900,
          user: {
            id: CUSTOMER_ID,
            email: "customer@grocerystore.ie",
            role: "CUSTOMER",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-03T10:00:00Z",
          },
        });
      }

      if (pathname === "/api/v1/auth/me") {
        expect(req.headers.get("Authorization")).toBe("Bearer cust-at-rotated-secret");
        return makeJsonResponse({
          id: CUSTOMER_ID,
          email: "customer@grocerystore.ie",
          role: "CUSTOMER",
          is_active: true,
          email_verified_at: null,
          created_at: "2026-12-03T10:00:00Z",
        });
      }

      if (pathname === "/api/v1/customers/me") {
        expect(req.headers.get("Authorization")).toBe("Bearer cust-at-rotated-secret");
        return makeJsonResponse({
          id: "88888888-8888-4888-8888-888888888888",
          user_id: CUSTOMER_ID,
          full_name: "Aoife Murphy",
          phone: "+353871234567",
          default_substitution_preference: "ALLOW_SIMILAR",
          created_at: "2026-12-03T10:00:00Z",
          updated_at: "2026-12-03T10:00:00Z",
        });
      }

      if (pathname === "/api/v1/checkout/config") {
        expect(req.headers.get("Authorization")).toBe("Bearer cust-at-rotated-secret");
        return makeJsonResponse({
          payment_mode: "STRIPE",
          stripe_publishable_key: "pk_test_123",
          local_simulation_enabled: false,
        });
      }

      if (pathname === "/api/v1/orders") {
        expect(req.headers.get("Authorization")).toBe("Bearer cust-at-rotated-secret");
        return makeJsonResponse({ items: [], total: 0, limit: 20, offset: 0 });
      }

      throw new Error(`Unexpected path: ${pathname}`);
    });

    try {
      const deps = {
        apiBaseUrl: "http://api.test",
        fetch: fetchMock as unknown as typeof fetch,
        isProduction: false,
        nowMs: nowSec * 1000,
      };

      const [configResp, ordersResp] = await Promise.all([
        handleCheckoutConfigGet(expiredCookie, deps),
        handleOrdersListGet(new Request("http://localhost:3000/api/orders"), expiredCookie, deps),
      ]);

      expect(refreshCount).toBe(1);
      expect(revokedFamily).toBe(false);
      expect(configResp.status).toBe(200);
      expect(ordersResp.status).toBe(200);

      for (const resp of [configResp, ordersResp]) {
        const setCookie = resp.headers.get("Set-Cookie");
        expect(setCookie).toBeTruthy();
        const cookiePair = setCookie?.split(";")[0] ?? "";
        const eqIdx = cookiePair.indexOf("=");
        const sealedVal = eqIdx >= 0 ? cookiePair.slice(eqIdx + 1) : "";
        const unsealed = unsealSessionCookie(sealedVal, { nowSeconds: nowSec });
        expect(unsealed).toMatchObject({
          at: "cust-at-rotated-secret",
          rt: "cust-rt-rotated-secret",
        });

        const bodyText = await resp.text();
        for (const secret of [
          "cust-at-expired-secret",
          "cust-rt-expired-secret",
          "cust-at-rotated-secret",
          "cust-rt-rotated-secret",
        ]) {
          expect(bodyText).not.toContain(secret);
        }
      }

      for (const spy of [logSpy, infoSpy, warnSpy, errorSpy, debugSpy]) {
        expect(spy).not.toHaveBeenCalled();
      }
    } finally {
      vi.restoreAllMocks();
    }
  });

  it("retrieves payment-session cleanly for PENDING_PAYMENT retry without leaking tokens", async () => {
    const badIdResp = await handleOrderPaymentSessionGet("not-a-uuid", undefined, {
      isProduction: false,
    });
    expect(badIdResp.status).toBe(400);

    const nowSec = Math.floor(Date.now() / 1000);
    const cookieVal = sealSessionCookie(
      {
        at: "cust-at-pay-session-secret",
        rt: "cust-rt-pay-session-secret",
        exp: nowSec + 300,
        rexp: nowSec + DEFAULT_REFRESH_TTL_SECONDS,
      },
      { nowSeconds: nowSec },
    );

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        makeJsonResponse({
          order_id: ORDER_ID,
          order_number: "ORD-1001",
          payment_intent_id: "pi_retry_123",
          client_secret: "pi_retry_123_secret_abc",
          stripe_status: "requires_payment_method",
          currency: "EUR",
          amount_eur: "28.50",
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse(
          {
            error: {
              code: "PAYMENT_SESSION_UNUSABLE",
              message: "Payment session can no longer be retried.",
            },
          },
          409,
        ),
      );

    const deps = {
      apiBaseUrl: "http://api.test",
      fetch: fetchMock,
      isProduction: false,
      nowMs: nowSec * 1000,
    };

    const okResp = await handleOrderPaymentSessionGet(ORDER_ID, cookieVal, deps);
    expect(okResp.status).toBe(200);
    const okText = await okResp.text();
    expect(okText).not.toContain("cust-at-pay-session-secret");
    expect(JSON.parse(okText)).toMatchObject({
      client_secret: "pi_retry_123_secret_abc",
      payment_intent_id: "pi_retry_123",
    });

    const unusableResp = await handleOrderPaymentSessionGet(ORDER_ID, cookieVal, deps);
    expect(unusableResp.status).toBe(409);
    expect(await unusableResp.json()).toMatchObject({
      error: { code: "PAYMENT_SESSION_UNUSABLE" },
    });
  });
});
