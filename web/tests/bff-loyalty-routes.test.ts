import { describe, expect, it, vi } from "vitest";
import { sealSessionCookie } from "@/lib/auth/session";
import { handleCheckoutPreviewPost } from "@/lib/checkout/bff-handlers";
import {
  handleAdminLoyaltyAdjustmentPost,
  handleAdminLoyaltyConfigGet,
  handleAdminLoyaltyConfigPatch,
  handleAdminLoyaltyCustomerDetailGet,
  handleAdminLoyaltyCustomersGet,
  handleCustomerLoyaltyAccountGet,
  handleCustomerLoyaltyTransactionsGet,
} from "@/lib/loyalty/bff-handlers";

const TEST_KEYRING = {
  activeVersion: "v1",
  keys: { v1: "test-web-session-secret-at-least-32-chars!!" },
};

const NOW_MS = Date.UTC(2026, 11, 8, 10, 0, 0);
const NOW_SEC = Math.floor(NOW_MS / 1000);
const CUST_ID = "11111111-1111-4111-8111-111111111111";
const SLOT_ID = "22222222-2222-4222-8222-222222222222";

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

describe("BFF loyalty handlers", () => {
  it("enforces STORE_MANAGER+ RBAC and blocks PICKER_STAFF on admin loyalty routes", async () => {
    const pickerCookie = makeCookie("PICKER_STAFF");

    expect(
      (
        await handleAdminLoyaltyConfigGet(pickerCookie, {
          keyring: TEST_KEYRING,
          nowMs: NOW_MS,
          isProduction: false,
        })
      ).status,
    ).toBe(403);

    expect(
      (
        await handleAdminLoyaltyCustomersGet(
          new Request("http://localhost:3000/api/admin/loyalty/customers"),
          pickerCookie,
          { keyring: TEST_KEYRING, nowMs: NOW_MS, isProduction: false },
        )
      ).status,
    ).toBe(403);

    expect(
      (
        await handleAdminLoyaltyAdjustmentPost(
          new Request(`http://localhost:3000/api/admin/loyalty/customers/${CUST_ID}/adjustments`, {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              Origin: "http://localhost:3000",
              "Idempotency-Key": "adj-1",
            },
            body: JSON.stringify({ points_delta: 50, reason: "Denied test" }),
          }),
          pickerCookie,
          CUST_ID,
          { keyring: TEST_KEYRING, nowMs: NOW_MS, isProduction: false },
        )
      ).status,
    ).toBe(403);
  });

  it("validates CSRF, UUID, Idempotency-Key and proxies manager loyalty CRUD cleanly", async () => {
    const managerCookie = makeCookie("STORE_MANAGER");

    const csrfDenied = await handleAdminLoyaltyConfigPatch(
      new Request("http://localhost:3000/api/admin/loyalty/config", {
        method: "PATCH",
        headers: {
          "Content-Type": "application/json",
          Origin: "https://evil.example",
        },
        body: JSON.stringify({ earn_points_per_eur: "2.00" }),
      }),
      managerCookie,
      { keyring: TEST_KEYRING, nowMs: NOW_MS, isProduction: false },
    );
    expect(csrfDenied.status).toBe(403);

    const missingIdem = await handleAdminLoyaltyAdjustmentPost(
      new Request(`http://localhost:3000/api/admin/loyalty/customers/${CUST_ID}/adjustments`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "http://localhost:3000",
        },
        body: JSON.stringify({ points_delta: 100, reason: "Missing key" }),
      }),
      managerCookie,
      CUST_ID,
      { keyring: TEST_KEYRING, nowMs: NOW_MS, isProduction: false },
    );
    expect(missingIdem.status).toBe(422);

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            is_enabled: true,
            earn_points_per_eur: "2.00",
            redeem_points_per_eur: 100,
            min_redeem_points: 100,
            max_redeem_pct_of_merchandise: 50,
            updated_at: "2026-12-08T10:00:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            id: "33333333-3333-4333-8333-333333333333",
            transaction_type: "ADMIN_ADJUSTMENT",
            points_delta: 250,
            balance_after: 250,
            reason: "Goodwill credit",
            created_at: "2026-12-08T10:01:00Z",
          }),
          { status: 201, headers: { "Content-Type": "application/json" } },
        ),
      );

    vi.stubGlobal("fetch", fetchMock);
    try {
      const cfgPatch = await handleAdminLoyaltyConfigPatch(
        new Request("http://localhost:3000/api/admin/loyalty/config", {
          method: "PATCH",
          headers: {
            "Content-Type": "application/json",
            Origin: "http://localhost:3000",
          },
          body: JSON.stringify({ earn_points_per_eur: "2.00" }),
        }),
        managerCookie,
        { keyring: TEST_KEYRING, nowMs: NOW_MS, isProduction: false },
      );
      expect(cfgPatch.status).toBe(200);
      const patchCall = fetchMock.mock.calls[0]?.[0] as Request;
      expect(JSON.parse(await patchCall.text())).toEqual({ earn_points_per_eur: "2.00" });

      const adjResp = await handleAdminLoyaltyAdjustmentPost(
        new Request(`http://localhost:3000/api/admin/loyalty/customers/${CUST_ID}/adjustments`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Origin: "http://localhost:3000",
            "Idempotency-Key": "adj-goodwill-1",
          },
          body: JSON.stringify({ points_delta: 250, reason: "Goodwill credit" }),
        }),
        managerCookie,
        CUST_ID,
        { keyring: TEST_KEYRING, nowMs: NOW_MS, isProduction: false },
      );
      expect(adjResp.status).toBe(201);
      const adjCall = fetchMock.mock.calls[1]?.[0] as Request;
      expect(adjCall.headers.get("Idempotency-Key")).toBe("adj-goodwill-1");
      expect(JSON.parse(await adjCall.text())).toEqual({
        points_delta: 250,
        reason: "Goodwill credit",
      });
    } finally {
      vi.unstubAllGlobals();
    }

    const badDetail = await handleAdminLoyaltyCustomerDetailGet(
      new Request("http://localhost:3000/api/admin/loyalty/customers/bad-id"),
      managerCookie,
      "bad-id",
      { keyring: TEST_KEYRING, nowMs: NOW_MS, isProduction: false },
    );
    expect(badDetail.status).toBe(422);
  });

  it("loads customer loyalty wallet/ledger and forwards loyalty_points_to_redeem on checkout preview", async () => {
    const custCookie = makeCookie("CUSTOMER");
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            customer_id: CUST_ID,
            points_balance: 500,
            redeemable_points: 500,
            estimated_redeemable_eur: "5.00",
            lifetime_points_earned: 600,
            lifetime_points_redeemed: 100,
            config: {
              is_enabled: true,
              earn_points_per_eur: "1.00",
              redeem_points_per_eur: 100,
              min_redeem_points: 100,
              max_redeem_pct_of_merchandise: 50,
              updated_at: "2026-12-08T10:00:00Z",
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({ items: [], total: 0, limit: 10, offset: 0 }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            fulfilment_type: "COLLECTION",
            slot_id: SLOT_ID,
            loyalty_points_to_redeem: 300,
            loyalty_discount_amount: "3.00",
            estimated_points_earned: 47,
            total_amount: "47.00",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );

    vi.stubGlobal("fetch", fetchMock);
    try {
      const acctResp = await handleCustomerLoyaltyAccountGet(custCookie, {
        keyring: TEST_KEYRING,
        nowMs: NOW_MS,
        isProduction: false,
      });
      expect(acctResp.status).toBe(200);
      expect((await acctResp.json()).points_balance).toBe(500);

      const txResp = await handleCustomerLoyaltyTransactionsGet(
        new Request("http://localhost:3000/api/loyalty/transactions?limit=10"),
        custCookie,
        { keyring: TEST_KEYRING, nowMs: NOW_MS, isProduction: false },
      );
      expect(txResp.status).toBe(200);

      const prevResp = await handleCheckoutPreviewPost(
        new Request("http://localhost:3000/api/checkout/preview", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Origin: "http://localhost:3000",
          },
          body: JSON.stringify({
            fulfilment_type: "COLLECTION",
            slot_id: SLOT_ID,
            loyalty_points_to_redeem: 300,
          }),
        }),
        custCookie,
        { keyring: TEST_KEYRING, nowMs: NOW_MS, isProduction: false },
      );
      expect(prevResp.status).toBe(200);
      const prevCall = fetchMock.mock.calls[2]?.[0] as Request;
      expect(JSON.parse(await prevCall.text())).toMatchObject({
        fulfilment_type: "COLLECTION",
        loyalty_points_to_redeem: 300,
      });
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
