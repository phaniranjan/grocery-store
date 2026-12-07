import { describe, expect, it, vi } from "vitest";
import { sealSessionCookie } from "@/lib/auth/session";
import {
  handleAdminPromotionDetailGet,
  handleAdminPromotionPatch,
  handleAdminPromotionRedemptionsGet,
  handleAdminPromotionsGet,
  handleAdminPromotionsPost,
  handleCustomerActivePromotionsGet,
  handleCustomerPromoValidatePost,
} from "@/lib/promotions/bff-handlers";

const TEST_KEYRING = {
  activeVersion: "v1",
  keys: { v1: "test-web-session-secret-at-least-32-chars!!" },
};

const NOW_MS = Date.UTC(2026, 11, 7, 14, 0, 0);
const NOW_SEC = Math.floor(NOW_MS / 1000);
const PROMO_ID = "11111111-1111-4111-8111-111111111111";

function makeCookie(role: "CUSTOMER" | "PICKER_STAFF" | "STORE_MANAGER" | "ADMIN"): string {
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

describe("BFF promotions handlers", () => {
  it("enforces STORE_MANAGER+ RBAC and blocks PICKER_STAFF on admin promotion routes", async () => {
    const pickerCookie = makeCookie("PICKER_STAFF");

    const listDenied = await handleAdminPromotionsGet(
      new Request("http://localhost:3000/api/admin/promotions"),
      pickerCookie,
      { keyring: TEST_KEYRING, nowMs: NOW_MS, isProduction: false },
    );
    expect(listDenied.status).toBe(403);

    const createDenied = await handleAdminPromotionsPost(
      new Request("http://localhost:3000/api/admin/promotions", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "http://localhost:3000",
        },
        body: JSON.stringify({ code: "SAVE10" }),
      }),
      pickerCookie,
      { keyring: TEST_KEYRING, nowMs: NOW_MS, isProduction: false },
    );
    expect(createDenied.status).toBe(403);

    const detailDenied = await handleAdminPromotionDetailGet(
      new Request(`http://localhost:3000/api/admin/promotions/${PROMO_ID}`),
      pickerCookie,
      PROMO_ID,
      { keyring: TEST_KEYRING, nowMs: NOW_MS, isProduction: false },
    );
    expect(detailDenied.status).toBe(403);

    const redemptionsDenied = await handleAdminPromotionRedemptionsGet(
      new Request(`http://localhost:3000/api/admin/promotions/${PROMO_ID}/redemptions`),
      pickerCookie,
      PROMO_ID,
      { keyring: TEST_KEYRING, nowMs: NOW_MS, isProduction: false },
    );
    expect(redemptionsDenied.status).toBe(403);
  });

  it("enforces CSRF, UUID validation, and proxies manager promotion CRUD and redemptions", async () => {
    const managerCookie = makeCookie("STORE_MANAGER");

    const csrfFail = await handleAdminPromotionsPost(
      new Request("http://localhost:3000/api/admin/promotions", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "https://evil.example",
        },
        body: JSON.stringify({ code: "BAD" }),
      }),
      managerCookie,
      { keyring: TEST_KEYRING, nowMs: NOW_MS, isProduction: false },
    );
    expect(csrfFail.status).toBe(403);

    const invalidUuid = await handleAdminPromotionDetailGet(
      new Request("http://localhost:3000/api/admin/promotions/not-a-uuid"),
      managerCookie,
      "not-a-uuid",
      { keyring: TEST_KEYRING, nowMs: NOW_MS, isProduction: false },
    );
    expect(invalidUuid.status).toBe(422);

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ items: [], total: 0, limit: 50, offset: 0 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            id: PROMO_ID,
            code: "HARVEST15",
            discount_type: "PERCENTAGE",
            discount_value: "15.00",
            min_order_eur: "25.00",
            max_discount_eur: "12.00",
            max_total_uses: 50,
            max_uses_per_customer: 1,
            current_uses: 0,
            starts_at: "2026-12-07T00:00:00Z",
            ends_at: "2026-12-14T00:00:00Z",
            is_active: true,
            lifecycle_status: "LIVE",
          }),
          { status: 201, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            id: PROMO_ID,
            code: "HARVEST15",
            discount_type: "PERCENTAGE",
            discount_value: "15.00",
            min_order_eur: "25.00",
            max_discount_eur: "12.00",
            max_total_uses: 50,
            max_uses_per_customer: 1,
            current_uses: 0,
            starts_at: "2026-12-07T00:00:00Z",
            ends_at: "2026-12-14T00:00:00Z",
            is_active: false,
            lifecycle_status: "INACTIVE",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            items: [],
            total: 0,
            limit: 10,
            offset: 0,
            total_discount_granted_eur: "0.00",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );

    vi.stubGlobal("fetch", fetchMock);
    try {
      const listResp = await handleAdminPromotionsGet(
        new Request("http://localhost:3000/api/admin/promotions?status=LIVE&code=HARV"),
        managerCookie,
        { keyring: TEST_KEYRING, nowMs: NOW_MS, isProduction: false },
      );
      expect(listResp.status).toBe(200);
      const calledArg = fetchMock.mock.calls[0]?.[0];
      const calledUrl = calledArg instanceof Request ? calledArg.url : String(calledArg);
      expect(calledUrl).toContain("status=LIVE");
      expect(calledUrl).toContain("code=HARV");

      const createResp = await handleAdminPromotionsPost(
        new Request("http://localhost:3000/api/admin/promotions", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Origin: "http://localhost:3000",
          },
          body: JSON.stringify({
            code: "HARVEST15",
            discount_type: "PERCENTAGE",
            discount_value: "15.00",
            starts_at: "2026-12-07T00:00:00Z",
            ends_at: "2026-12-14T00:00:00Z",
          }),
        }),
        managerCookie,
        { keyring: TEST_KEYRING, nowMs: NOW_MS, isProduction: false },
      );
      expect(createResp.status).toBe(201);
      const createCall = fetchMock.mock.calls[1]?.[0];
      expect(createCall).toBeInstanceOf(Request);
      expect(JSON.parse(await (createCall as Request).text())).toMatchObject({
        code: "HARVEST15",
        discount_type: "PERCENTAGE",
        discount_value: "15.00",
      });

      const patchResp = await handleAdminPromotionPatch(
        new Request(`http://localhost:3000/api/admin/promotions/${PROMO_ID}`, {
          method: "PATCH",
          headers: {
            "Content-Type": "application/json",
            Origin: "http://localhost:3000",
          },
          body: JSON.stringify({ is_active: false }),
        }),
        managerCookie,
        PROMO_ID,
        { keyring: TEST_KEYRING, nowMs: NOW_MS, isProduction: false },
      );
      expect(patchResp.status).toBe(200);
      const patchCall = fetchMock.mock.calls[2]?.[0];
      expect(patchCall).toBeInstanceOf(Request);
      expect(JSON.parse(await (patchCall as Request).text())).toEqual({ is_active: false });

      const redemptionsResp = await handleAdminPromotionRedemptionsGet(
        new Request(`http://localhost:3000/api/admin/promotions/${PROMO_ID}/redemptions?limit=10`),
        managerCookie,
        PROMO_ID,
        { keyring: TEST_KEYRING, nowMs: NOW_MS, isProduction: false },
      );
      expect(redemptionsResp.status).toBe(200);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("supports anonymous active promo listing and authenticated promo validation", async () => {
    const custCookie = makeCookie("CUSTOMER");
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ items: [], total: 0 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            valid: true,
            code: "WELCOME5",
            discount_amount: "5.00",
            merchandise_subtotal_incl_vat: "25.00",
            line_allocations: ["5.00"],
            discounted_subtotal_incl_vat: "20.00",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );

    vi.stubGlobal("fetch", fetchMock);
    try {
      const anonResp = await handleCustomerActivePromotionsGet(
        new Request("http://localhost:3000/api/promotions/active"),
        undefined,
        { keyring: TEST_KEYRING, nowMs: NOW_MS, isProduction: false },
      );
      expect(anonResp.status).toBe(200);

      const validateResp = await handleCustomerPromoValidatePost(
        new Request("http://localhost:3000/api/promotions/validate", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Origin: "http://localhost:3000",
          },
          body: JSON.stringify({ code: "WELCOME5" }),
        }),
        custCookie,
        { keyring: TEST_KEYRING, nowMs: NOW_MS, isProduction: false },
      );
      expect(validateResp.status).toBe(200);
      expect((await validateResp.json()).discount_amount).toBe("5.00");
      const validateCall = fetchMock.mock.calls[1]?.[0];
      expect(validateCall).toBeInstanceOf(Request);
      expect(JSON.parse(await (validateCall as Request).text())).toEqual({ code: "WELCOME5" });
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
