import { describe, expect, it, vi } from "vitest";
import { DEFAULT_REFRESH_TTL_SECONDS, sealSessionCookie } from "@/lib/auth/session";
import {
  handleCartClearDelete,
  handleCartGet,
  handleCartItemAddPost,
  handleCartItemRemoveDelete,
  handleCartItemUpdatePatch,
  handleCartMergePost,
} from "@/lib/cart/bff-handlers";
import {
  handleCustomerLoginPost,
  handleCustomerLogoutPost,
  handleCustomerMeGet,
  handleCustomerRegisterPost,
} from "@/lib/customer-auth/bff-handlers";

const PRODUCT_ID = "33333333-3333-4333-8333-333333333333";
const CUSTOMER_ID = "77777777-7777-4777-8777-777777777777";
const USER_ID = "88888888-8888-4888-8888-888888888888";

function makeJsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const SAMPLE_CUSTOMER_USER = {
  id: USER_ID,
  email: "shopper@example.ie",
  role: "CUSTOMER",
  is_active: true,
  email_verified_at: null,
  created_at: "2026-12-01T10:00:00Z",
};

const SAMPLE_CUSTOMER_PROFILE = {
  id: CUSTOMER_ID,
  user_id: USER_ID,
  email: "shopper@example.ie",
  first_name: "Aoife",
  last_name: "Byrne",
  phone: "+353871234567",
  default_substitution_pref: "ALLOW_SIMILAR",
  marketing_opt_in: false,
  anonymized_at: null,
  created_at: "2026-12-01T10:00:00Z",
  updated_at: "2026-12-01T10:00:00Z",
};

const SAMPLE_CART_RESPONSE = {
  id: "99999999-9999-4999-8999-999999999999",
  customer_id: CUSTOMER_ID,
  promo_code: null,
  items: [],
  item_count: 0,
  availability_advisory: true,
  has_warnings: false,
  has_price_changes: false,
  has_stock_issues: false,
  subtotal_incl_vat: "0.00",
  deposit_total: "0.00",
  vat_total: "0.00",
  vat_buckets: [],
  estimated_total_incl_vat: "0.00",
  tax_config_confirmed: true,
  updated_at: "2026-12-04T00:00:00Z",
};

describe("customer auth BFF handlers", () => {
  it("logs in customer, verifies /customers/me, and sets grocery_customer_session cookie", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        makeJsonResponse({
          access_token: "cust-at-1",
          refresh_token: "cust-rt-1",
          token_type: "bearer",
          expires_in: 900,
        }),
      )
      .mockResolvedValueOnce(makeJsonResponse(SAMPLE_CUSTOMER_USER))
      .mockResolvedValueOnce(makeJsonResponse(SAMPLE_CUSTOMER_PROFILE));

    const resp = await handleCustomerLoginPost(
      new Request("http://localhost:3000/api/customer/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({ email: "shopper@example.ie", password: "Password123!" }),
      }),
      { apiBaseUrl: "http://api.test", fetch: fetchMock, isProduction: false, nowMs: 1_700_000_000_000 },
    );

    expect(resp.status).toBe(200);
    expect(resp.headers.get("Set-Cookie")).toContain("grocery_customer_session=");
    const payload = (await resp.json()) as { authenticated: boolean; profile: { first_name: string } };
    expect(payload.authenticated).toBe(true);
    expect(payload.profile.first_name).toBe("Aoife");
  });

  it("revokes tokens and rejects login with 403 when user lacks a customer profile", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        makeJsonResponse({
          access_token: "staff-at",
          refresh_token: "staff-rt",
          token_type: "bearer",
          expires_in: 900,
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({ ...SAMPLE_CUSTOMER_USER, role: "ADMIN" }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({ error: { code: "CUSTOMER_PROFILE_NOT_FOUND", message: "Missing" } }, 404),
      )
      .mockResolvedValueOnce(new Response(null, { status: 204 }));

    const resp = await handleCustomerLoginPost(
      new Request("http://localhost:3000/api/customer/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({ email: "admin@example.ie", password: "Password123!" }),
      }),
      { apiBaseUrl: "http://api.test", fetch: fetchMock, isProduction: false },
    );

    expect(resp.status).toBe(403);
    expect((await resp.json()) as { error: { code: string } }).toMatchObject({
      error: { code: "CUSTOMER_PROFILE_REQUIRED" },
    });
    expect(fetchMock).toHaveBeenCalledTimes(4);
  });

  it("registers customer and seals HttpOnly customer session cookie", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        makeJsonResponse(
          {
            access_token: "reg-at",
            refresh_token: "reg-rt",
            token_type: "bearer",
            expires_in: 900,
            user: SAMPLE_CUSTOMER_USER,
          },
          201,
        ),
      )
      .mockResolvedValueOnce(makeJsonResponse(SAMPLE_CUSTOMER_PROFILE));

    const resp = await handleCustomerRegisterPost(
      new Request("http://localhost:3000/api/customer/auth/register", {
        method: "POST",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({
          email: "shopper@example.ie",
          password: "Password123!",
          first_name: "Aoife",
          last_name: "Byrne",
          phone: "+353871234567",
          default_substitution_pref: "ALLOW_SIMILAR",
          marketing_opt_in: false,
        }),
      }),
      { apiBaseUrl: "http://api.test", fetch: fetchMock, isProduction: false },
    );

    expect(resp.status).toBe(201);
    expect(resp.headers.get("Set-Cookie")).toContain("grocery_customer_session=");
  });

  it("returns unauthenticated state cleanly for guests and rotates expiring customer sessions within rexp", async () => {
    const guestResp = await handleCustomerMeGet(undefined, { isProduction: false });
    expect(guestResp.status).toBe(200);
    expect(await guestResp.json()).toEqual({ authenticated: false, user: null, profile: null });

    const nowSec = 1_700_000_000;
    const cookieVal = sealSessionCookie({
      at: "old-at",
      rt: "old-rt",
      exp: nowSec - 10,
      rexp: nowSec + 300,
    });

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        makeJsonResponse({
          access_token: "new-at",
          refresh_token: "new-rt",
          token_type: "bearer",
          expires_in: 900,
        }),
      )
      .mockResolvedValueOnce(makeJsonResponse(SAMPLE_CUSTOMER_USER))
      .mockResolvedValueOnce(makeJsonResponse(SAMPLE_CUSTOMER_PROFILE));

    const refreshedResp = await handleCustomerMeGet(cookieVal, {
      apiBaseUrl: "http://api.test",
      fetch: fetchMock,
      isProduction: false,
      nowMs: nowSec * 1000,
    });

    expect(refreshedResp.status).toBe(200);
    const setCookie = refreshedResp.headers.get("Set-Cookie") ?? "";
    expect(setCookie).toContain("Max-Age=300");
    expect((await refreshedResp.json()) as { authenticated: boolean }).toMatchObject({
      authenticated: true,
    });
  });

  it("returns 503 when backend customer logout fails", async () => {
    const nowSec = 1_700_000_000;
    const cookieVal = sealSessionCookie({
      at: "valid-at",
      rt: "valid-rt",
      exp: nowSec + 600,
      rexp: nowSec + DEFAULT_REFRESH_TTL_SECONDS,
    });

    const fetchMock = vi.fn().mockRejectedValue(new TypeError("ECONNREFUSED"));
    const resp = await handleCustomerLogoutPost(
      new Request("http://localhost:3000/api/customer/auth/logout", {
        method: "POST",
        headers: { Origin: "http://localhost:3000" },
      }),
      cookieVal,
      { apiBaseUrl: "http://api.test", fetch: fetchMock, isProduction: false, nowMs: nowSec * 1000 },
    );

    expect(resp.status).toBe(503);
    expect((await resp.json()) as { error: { code: string } }).toMatchObject({
      error: { code: "LOGOUT_FAILED" },
    });
  });

  it("normalizes Irish phone on registration, forwards validation details, and rejects invalid substitution/phone", async () => {
    const badSubResp = await handleCustomerRegisterPost(
      new Request("http://localhost:3000/api/customer/auth/register", {
        method: "POST",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({
          email: "shopper@example.ie",
          password: "Password123!",
          first_name: "Aoife",
          last_name: "Byrne",
          phone: "087 123 4567",
          default_substitution_pref: "INVALID_OPTION",
        }),
      }),
      { isProduction: false },
    );
    expect(badSubResp.status).toBe(422);
    expect((await badSubResp.json()) as { error: { code: string } }).toMatchObject({
      error: { code: "INVALID_SUBSTITUTION_PREF" },
    });

    const badPhoneResp = await handleCustomerRegisterPost(
      new Request("http://localhost:3000/api/customer/auth/register", {
        method: "POST",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({
          email: "shopper@example.ie",
          password: "Password123!",
          first_name: "Aoife",
          last_name: "Byrne",
          phone: "abcde",
        }),
      }),
      { isProduction: false },
    );
    expect(badPhoneResp.status).toBe(422);

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        makeJsonResponse(
          {
            error: {
              code: "VALIDATION_ERROR",
              message: "password: String should have at least 10 characters",
              details: [{ field: "password", message: "String should have at least 10 characters" }],
            },
          },
          422,
        ),
      );

    const backend422Resp = await handleCustomerRegisterPost(
      new Request("http://localhost:3000/api/customer/auth/register", {
        method: "POST",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({
          email: "shopper@example.ie",
          password: "Password123!",
          first_name: "Aoife",
          last_name: "Byrne",
          phone: "087 123 4567",
        }),
      }),
      { apiBaseUrl: "http://api.test", fetch: fetchMock, isProduction: false },
    );
    expect(backend422Resp.status).toBe(422);
    const forwardedReq = fetchMock.mock.calls[0]?.[0] as Request;
    const forwardedBody = (await forwardedReq.clone().json()) as { phone: string };
    expect(forwardedBody.phone).toBe("+353871234567");
    expect((await backend422Resp.json()) as { error: { details: unknown } }).toMatchObject({
      error: {
        code: "VALIDATION_ERROR",
        message: "password: String should have at least 10 characters",
        details: [{ field: "password", message: "String should have at least 10 characters" }],
      },
    });
  });

  it("preserves INACTIVE_ACCOUNT message on customer login 401", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      makeJsonResponse(
        {
          error: {
            code: "INACTIVE_ACCOUNT",
            message: "Customer account is disabled.",
          },
        },
        401,
      ),
    );
    const resp = await handleCustomerLoginPost(
      new Request("http://localhost:3000/api/customer/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({ email: "disabled@example.ie", password: "Password123!" }),
      }),
      { apiBaseUrl: "http://api.test", fetch: fetchMock, isProduction: false },
    );
    expect(resp.status).toBe(401);
    expect((await resp.json()) as { error: { code: string; message: string } }).toMatchObject({
      error: { code: "INACTIVE_ACCOUNT", message: "Customer account is disabled." },
    });
  });
});

describe("customer cart BFF handlers", () => {
  const nowSec = 1_700_000_000;
  const validCookie = sealSessionCookie({
    at: "cust-at",
    rt: "cust-rt",
    exp: nowSec + 600,
    rexp: nowSec + DEFAULT_REFRESH_TTL_SECONDS,
  });

  it("rejects unauthenticated cart reads and cross-origin mutations", async () => {
    const unauth = await handleCartGet(undefined, { isProduction: false });
    expect(unauth.status).toBe(401);

    const csrfAdd = await handleCartItemAddPost(
      new Request("http://localhost:3000/api/cart/items", {
        method: "POST",
        headers: { "Content-Type": "application/json", Origin: "https://evil.example" },
        body: JSON.stringify({ product_id: PRODUCT_ID, quantity: "1" }),
      }),
      validCookie,
      { isProduction: false, nowMs: nowSec * 1000 },
    );
    expect(csrfAdd.status).toBe(403);
  });

  it("validates UUIDs, quantities, and forwards GET/POST/PATCH/DELETE/MERGE to FastAPI", async () => {
    const badId = await handleCartItemUpdatePatch(
      new Request("http://localhost:3000/api/cart/items/bad", {
        method: "PATCH",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({ quantity: "2" }),
      }),
      "bad-id",
      validCookie,
      { isProduction: false, nowMs: nowSec * 1000 },
    );
    expect(badId.status).toBe(400);

    const zeroAdd = await handleCartItemAddPost(
      new Request("http://localhost:3000/api/cart/items", {
        method: "POST",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({ product_id: PRODUCT_ID, quantity: 0 }),
      }),
      validCookie,
      { isProduction: false, nowMs: nowSec * 1000 },
    );
    expect(zeroAdd.status).toBe(422);

    const fetchMock = vi
      .fn()
      .mockImplementation(() => Promise.resolve(makeJsonResponse(SAMPLE_CART_RESPONSE)));
    const deps = {
      apiBaseUrl: "http://api.test",
      fetch: fetchMock,
      isProduction: false,
      nowMs: nowSec * 1000,
    };

    const getResp = await handleCartGet(validCookie, deps);
    expect(getResp.status).toBe(200);
    expect(getResp.headers.get("Cache-Control")).toBe("no-store");

    const addResp = await handleCartItemAddPost(
      new Request("http://localhost:3000/api/cart/items", {
        method: "POST",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({
          product_id: PRODUCT_ID,
          quantity: "1.500",
          substitution_pref: "REFUND",
        }),
      }),
      validCookie,
      deps,
    );
    expect(addResp.status).toBe(200);

    const patchResp = await handleCartItemUpdatePatch(
      new Request(`http://localhost:3000/api/cart/items/${PRODUCT_ID}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({ quantity: "2" }),
      }),
      PRODUCT_ID,
      validCookie,
      deps,
    );
    expect(patchResp.status).toBe(200);

    const delItemResp = await handleCartItemRemoveDelete(
      new Request(`http://localhost:3000/api/cart/items/${PRODUCT_ID}`, {
        method: "DELETE",
        headers: { Origin: "http://localhost:3000" },
      }),
      PRODUCT_ID,
      validCookie,
      deps,
    );
    expect(delItemResp.status).toBe(200);

    const clearResp = await handleCartClearDelete(
      new Request("http://localhost:3000/api/cart", {
        method: "DELETE",
        headers: { Origin: "http://localhost:3000" },
      }),
      validCookie,
      deps,
    );
    expect(clearResp.status).toBe(200);

    fetchMock.mockResolvedValueOnce(
      makeJsonResponse({
        cart: SAMPLE_CART_RESPONSE,
        notices: [
          {
            product_id: PRODUCT_ID,
            code: "MERGED",
            message: "Merged 2 units",
            requested_quantity: "2.000",
            applied_quantity: "2.000",
          },
        ],
      }),
    );
    const mergeResp = await handleCartMergePost(
      new Request("http://localhost:3000/api/cart/merge", {
        method: "POST",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({
          items: [{ product_id: PRODUCT_ID, quantity: "2" }],
        }),
      }),
      validCookie,
      deps,
    );
    expect(mergeResp.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledTimes(6);
  });
});
