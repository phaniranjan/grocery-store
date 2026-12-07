import { describe, expect, it, vi } from "vitest";
import { getSessionCookieName, sealSessionCookie } from "@/lib/auth/session";
import {
  handlePurchaseOrderCloseShortPost,
  handlePurchaseOrderDraftFromLowStockPost,
  handlePurchaseOrderReceivePost,
  handlePurchaseOrderSubmitPost,
  handlePurchaseOrdersListGet,
  handleSupplierCreatePost,
  handleSuppliersListGet,
} from "@/lib/purchasing/bff-handlers";

const TEST_KEYRING = {
  activeVersion: "v1",
  keys: { v1: "test-web-session-secret-at-least-32-chars!!" },
};

const NOW_MS = Date.UTC(2026, 11, 7, 12, 0, 0);
const NOW_SEC = Math.floor(NOW_MS / 1000);
const SUPPLIER_ID = "11111111-1111-1111-1111-111111111111";
const PO_ID = "22222222-2222-2222-2222-222222222222";
const PO_ITEM_ID = "33333333-3333-3333-3333-333333333333";

function makeCookie(
  accessExpOffset = 600,
  role?: "CUSTOMER" | "PICKER_STAFF" | "STORE_MANAGER" | "ADMIN",
): string {
  return sealSessionCookie(
    {
      at: "access-token-1",
      rt: "refresh-token-1",
      exp: NOW_SEC + accessExpOffset,
      rexp: NOW_SEC + 86400,
      ...(role ? { role } : {}),
    },
    { keyring: TEST_KEYRING },
  );
}

describe("BFF admin purchasing handlers", () => {
  it("returns 401 when unauthenticated and 403 for CUSTOMER and PICKER_STAFF", async () => {
    const unauth = await handleSuppliersListGet(
      new Request("http://localhost:3000/api/admin/purchasing/suppliers"),
      undefined,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS },
    );
    expect(unauth.status).toBe(401);
    expect(unauth.headers.get("Set-Cookie")).toContain("Max-Age=0");

    const fetchMock = vi.fn<typeof fetch>();
    const customerResp = await handlePurchaseOrdersListGet(
      new Request("http://localhost:3000/api/admin/purchasing/purchase-orders"),
      makeCookie(600, "CUSTOMER"),
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
    );
    expect(customerResp.status).toBe(403);
    expect(customerResp.headers.get("Set-Cookie")).toContain("Max-Age=0");

    const pickerCookie = makeCookie(600, "PICKER_STAFF");
    for (const resp of [
      await handleSuppliersListGet(
        new Request("http://localhost:3000/api/admin/purchasing/suppliers"),
        pickerCookie,
        { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
      ),
      await handleSupplierCreatePost(
        new Request("http://localhost:3000/api/admin/purchasing/suppliers", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Origin: "http://localhost:3000",
            Host: "localhost:3000",
          },
          body: JSON.stringify({ code: "SUP-X", name: "Blocked Supplier" }),
        }),
        pickerCookie,
        { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
      ),
      await handlePurchaseOrdersListGet(
        new Request("http://localhost:3000/api/admin/purchasing/purchase-orders"),
        pickerCookie,
        { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
      ),
      await handlePurchaseOrderReceivePost(
        new Request(`http://localhost:3000/api/admin/purchasing/purchase-orders/${PO_ID}/receive`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Origin: "http://localhost:3000",
            Host: "localhost:3000",
            "Idempotency-Key": "grn-picker-blocked",
          },
          body: JSON.stringify({
            items: [{ purchase_order_item_id: PO_ITEM_ID, accepted_qty: "1" }],
          }),
        }),
        PO_ID,
        pickerCookie,
        { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
      ),
      await handlePurchaseOrderCloseShortPost(
        new Request(
          `http://localhost:3000/api/admin/purchasing/purchase-orders/${PO_ID}/close-short`,
          {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              Origin: "http://localhost:3000",
              Host: "localhost:3000",
            },
            body: JSON.stringify({ reason: "Picker denied" }),
          },
        ),
        PO_ID,
        pickerCookie,
        { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
      ),
    ]) {
      expect(resp.status).toBe(403);
      const body = (await resp.json()) as { error: { code: string } };
      expect(body.error.code).toBe("INSUFFICIENT_PERMISSIONS");
      expect(resp.headers.get("Set-Cookie")).toBeNull();
    }
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("enforces same-origin CSRF, UUID validation, and Idempotency-Key on receive", async () => {
    const mgrCookie = makeCookie(600, "STORE_MANAGER");

    const csrfRejected = await handleSupplierCreatePost(
      new Request("http://localhost:3000/api/admin/purchasing/suppliers", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "https://evil.example",
          Host: "localhost:3000",
        },
        body: JSON.stringify({ code: "SUP-1", name: "Evil" }),
      }),
      mgrCookie,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS },
    );
    expect(csrfRejected.status).toBe(403);

    const badPoId = await handlePurchaseOrderSubmitPost(
      new Request("http://localhost:3000/api/admin/purchasing/purchase-orders/bad-uuid/submit", {
        method: "POST",
        headers: { Origin: "http://localhost:3000", Host: "localhost:3000" },
      }),
      "bad-uuid",
      mgrCookie,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS },
    );
    expect(badPoId.status).toBe(400);

    const missingKey = await handlePurchaseOrderReceivePost(
      new Request(`http://localhost:3000/api/admin/purchasing/purchase-orders/${PO_ID}/receive`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "http://localhost:3000",
          Host: "localhost:3000",
        },
        body: JSON.stringify({
          items: [{ purchase_order_item_id: PO_ITEM_ID, accepted_qty: "5" }],
        }),
      }),
      PO_ID,
      mgrCookie,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS },
    );
    expect(missingKey.status).toBe(422);
    const body = (await missingKey.json()) as { error: { code: string } };
    expect(body.error.code).toBe("MISSING_IDEMPOTENCY_KEY");
  });

  it("rotates expired access token, drafts low-stock PO, and forwards Idempotency-Key on receive", async () => {
    const expiredManagerCookie = makeCookie(-10, "STORE_MANAGER");
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            access_token: "rotated-access-2",
            refresh_token: "rotated-refresh-2",
            token_type: "bearer",
            expires_in: 900,
            user: {
              id: "44444444-4444-4444-4444-444444444444",
              email: "manager@grocerystore.ie",
              role: "STORE_MANAGER",
              is_active: true,
              email_verified_at: null,
              created_at: "2026-12-01T10:00:00Z",
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            id: "44444444-4444-4444-4444-444444444444",
            email: "manager@grocerystore.ie",
            role: "STORE_MANAGER",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-01T10:00:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            id: PO_ID,
            po_number: "PO-20261207-ABC123",
            status: "DRAFT",
          }),
          { status: 201, headers: { "Content-Type": "application/json" } },
        ),
      );

    const draftResp = await handlePurchaseOrderDraftFromLowStockPost(
      new Request(
        "http://localhost:3000/api/admin/purchasing/purchase-orders/from-low-stock",
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Origin: "http://localhost:3000",
            Host: "localhost:3000",
          },
          body: JSON.stringify({ supplier_id: SUPPLIER_ID }),
        },
      ),
      expiredManagerCookie,
      {
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
        apiBaseUrl: "http://127.0.0.1:8000",
        fetch: fetchMock,
      },
    );
    expect(draftResp.status).toBe(201);
    expect(draftResp.headers.get("Set-Cookie")).toContain(`${getSessionCookieName(false)}=`);

    const receiveFetch = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          replayed: false,
          receipt: { id: "55555555-5555-5555-5555-555555555555", receipt_number: "GRN-001" },
          purchase_order: { id: PO_ID, status: "PARTIALLY_RECEIVED" },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    const receiveResp = await handlePurchaseOrderReceivePost(
      new Request(`http://localhost:3000/api/admin/purchasing/purchase-orders/${PO_ID}/receive`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "http://localhost:3000",
          Host: "localhost:3000",
          "Idempotency-Key": "grn-idem-77",
        },
        body: JSON.stringify({
          items: [{ purchase_order_item_id: PO_ITEM_ID, accepted_qty: "70" }],
        }),
      }),
      PO_ID,
      makeCookie(600, "ADMIN"),
      {
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
        apiBaseUrl: "http://127.0.0.1:8000",
        fetch: receiveFetch,
      },
    );
    expect(receiveResp.status).toBe(200);
    const init = receiveFetch.mock.calls[0]?.[1];
    expect((init?.headers as Record<string, string>)["Idempotency-Key"]).toBe("grn-idem-77");
  });
});
