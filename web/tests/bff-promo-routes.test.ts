import { describe, expect, it, vi } from "vitest";
import { DEFAULT_REFRESH_TTL_SECONDS, sealSessionCookie } from "@/lib/auth/session";
import {
  handleCartPromoApplyPost,
  handleCartPromoRemoveDelete,
} from "@/lib/cart/bff-handlers";

const CUSTOMER_ID = "77777777-7777-4777-8777-777777777777";

const SAMPLE_CART_WITH_PROMO = {
  id: "99999999-9999-4999-8999-999999999999",
  customer_id: CUSTOMER_ID,
  promo_code: "WELCOME5",
  items: [],
  item_count: 1,
  availability_advisory: true,
  has_warnings: false,
  has_price_changes: false,
  has_stock_issues: false,
  subtotal_incl_vat: "24.00",
  discount_amount: "5.00",
  promo_warning_code: null,
  promo_warning: null,
  deposit_total: "0.00",
  vat_total: "0.00",
  vat_buckets: [],
  estimated_total_incl_vat: "19.00",
  tax_config_confirmed: true,
  updated_at: "2026-12-05T08:00:00Z",
};

function makeJsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("cart promo BFF handlers", () => {
  const nowSec = 1_700_000_000;
  const validCookie = sealSessionCookie({
    at: "cust-at",
    rt: "cust-rt",
    exp: nowSec + 600,
    rexp: nowSec + DEFAULT_REFRESH_TTL_SECONDS,
  });

  it("enforces same-origin CSRF and customer session on promo apply and remove", async () => {
    const csrfApply = await handleCartPromoApplyPost(
      new Request("http://localhost:3000/api/cart/promo", {
        method: "POST",
        headers: { "Content-Type": "application/json", Origin: "https://evil.example" },
        body: JSON.stringify({ code: "WELCOME5" }),
      }),
      validCookie,
      { isProduction: false, nowMs: nowSec * 1000 },
    );
    expect(csrfApply.status).toBe(403);

    const csrfRemove = await handleCartPromoRemoveDelete(
      new Request("http://localhost:3000/api/cart/promo", {
        method: "DELETE",
        headers: { Origin: "https://evil.example" },
      }),
      validCookie,
      { isProduction: false, nowMs: nowSec * 1000 },
    );
    expect(csrfRemove.status).toBe(403);

    const unauthApply = await handleCartPromoApplyPost(
      new Request("http://localhost:3000/api/cart/promo", {
        method: "POST",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({ code: "WELCOME5" }),
      }),
      undefined,
      { isProduction: false, nowMs: nowSec * 1000 },
    );
    expect(unauthApply.status).toBe(401);
  });

  it("validates promo code input and proxies apply/remove with Bearer token only", async () => {
    const blankPromo = await handleCartPromoApplyPost(
      new Request("http://localhost:3000/api/cart/promo", {
        method: "POST",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({ code: "   " }),
      }),
      validCookie,
      { isProduction: false, nowMs: nowSec * 1000 },
    );
    expect(blankPromo.status).toBe(422);

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(makeJsonResponse(SAMPLE_CART_WITH_PROMO))
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...SAMPLE_CART_WITH_PROMO,
          promo_code: null,
          discount_amount: "0.00",
          estimated_total_incl_vat: "24.00",
        }),
      );
    const deps = {
      apiBaseUrl: "http://api.test",
      fetch: fetchMock,
      isProduction: false,
      nowMs: nowSec * 1000,
    };

    const applyResp = await handleCartPromoApplyPost(
      new Request("http://localhost:3000/api/cart/promo", {
        method: "POST",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({ code: "  WELCOME5  " }),
      }),
      validCookie,
      deps,
    );
    expect(applyResp.status).toBe(200);
    expect(applyResp.headers.get("Cache-Control")).toBe("no-store");
    const applyBodyText = await applyResp.text();
    expect(applyBodyText).not.toContain("cust-at");
    expect(JSON.parse(applyBodyText).promo_code).toBe("WELCOME5");

    const firstCall = fetchMock.mock.calls[0]?.[0] as Request;
    expect(firstCall.method).toBe("POST");
    expect(firstCall.url).toBe("http://api.test/api/v1/cart/promo");
    expect(firstCall.headers.get("Authorization")).toBe("Bearer cust-at");
    expect(await firstCall.json()).toEqual({ code: "WELCOME5" });

    const removeResp = await handleCartPromoRemoveDelete(
      new Request("http://localhost:3000/api/cart/promo", {
        method: "DELETE",
        headers: { Origin: "http://localhost:3000" },
      }),
      validCookie,
      deps,
    );
    expect(removeResp.status).toBe(200);
    expect((await removeResp.json()) as { promo_code: string | null }).toMatchObject({
      promo_code: null,
    });
    const secondCall = fetchMock.mock.calls[1]?.[0] as Request;
    expect(secondCall.method).toBe("DELETE");
    expect(secondCall.url).toBe("http://api.test/api/v1/cart/promo");
  });

  it("maps backend promo rejection envelopes transparently", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      makeJsonResponse(
        {
          error: {
            code: "PROMO_NOT_FOUND",
            message: "Promotion code was not found.",
          },
        },
        404,
      ),
    );
    const resp = await handleCartPromoApplyPost(
      new Request("http://localhost:3000/api/cart/promo", {
        method: "POST",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({ code: "MISSING" }),
      }),
      validCookie,
      {
        apiBaseUrl: "http://api.test",
        fetch: fetchMock,
        isProduction: false,
        nowMs: nowSec * 1000,
      },
    );
    expect(resp.status).toBe(404);
    expect((await resp.json()) as { error: { code: string } }).toMatchObject({
      error: { code: "PROMO_NOT_FOUND" },
    });
  });
});
