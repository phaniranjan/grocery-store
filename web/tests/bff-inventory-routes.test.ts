import { describe, expect, it, vi } from "vitest";
import { getSessionCookieName, sealSessionCookie } from "@/lib/auth/session";
import {
  handleInventoryAdjustPost,
  handleInventoryBulkImportPost,
  handleInventoryExportGet,
  handleInventoryListGet,
  handleInventoryMovementsGet,
} from "@/lib/inventory/bff-handlers";

const TEST_KEYRING = {
  activeVersion: "v1",
  keys: { v1: "test-web-session-secret-at-least-32-chars!!" },
};

const NOW_MS = Date.UTC(2026, 11, 3, 12, 0, 0);
const NOW_SEC = Math.floor(NOW_MS / 1000);
const PRODUCT_ID = "11111111-1111-1111-1111-111111111111";

function makeValidCookie(accessExpOffset = 600, role?: "CUSTOMER" | "PICKER_STAFF" | "STORE_MANAGER" | "ADMIN"): string {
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

describe("BFF inventory handlers", () => {
  it("returns 401 and clears cookie when unauthenticated on inventory list", async () => {
    const response = await handleInventoryListGet(
      new Request("http://localhost:3000/api/admin/inventory"),
      undefined,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS },
    );

    expect(response.status).toBe(401);
    expect(response.headers.get("Set-Cookie")).toContain(`${getSessionCookieName(false)}=`);
    expect(response.headers.get("Set-Cookie")).toContain("Max-Age=0");
  });

  it("forwards inventory list filters with Bearer token and rotates expired access token", async () => {
    const expiredAccessCookie = makeValidCookie(-10);
    const fetchMock = vi
      .fn<typeof fetch>()
      // 1. POST /api/v1/auth/refresh
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            access_token: "rotated-access-2",
            refresh_token: "rotated-refresh-2",
            token_type: "bearer",
            expires_in: 900,
            user: {
              id: "22222222-2222-2222-2222-222222222222",
              email: "manager@grocerystore.ie",
              role: "STORE_MANAGER",
              is_active: true,
              email_verified_at: null,
              created_at: "2026-12-03T10:00:00Z",
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      // 2. GET /api/v1/auth/me
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            id: "22222222-2222-2222-2222-222222222222",
            email: "manager@grocerystore.ie",
            role: "STORE_MANAGER",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-03T10:00:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      // 3. GET /api/v1/admin/inventory
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            items: [],
            total: 0,
            limit: 20,
            offset: 0,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );

    const response = await handleInventoryListGet(
      new Request(
        "http://localhost:3000/api/admin/inventory?q=milk&low_stock_only=true&limit=20&offset=0",
      ),
      expiredAccessCookie,
      {
        apiBaseUrl: "http://localhost:8000",
        fetch: fetchMock,
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
      },
    );

    expect(response.status).toBe(200);
    expect(response.headers.get("Cache-Control")).toBe("no-store");
    expect(response.headers.get("Set-Cookie")).toContain(`${getSessionCookieName(false)}=`);

    const thirdCall = fetchMock.mock.calls[2];
    const requestedUrl =
      thirdCall?.[0] instanceof Request ? thirdCall[0].url : String(thirdCall?.[0]);
    expect(requestedUrl).toContain("/api/v1/admin/inventory");
    expect(requestedUrl).toContain("q=milk");
    expect(requestedUrl).toContain("low_stock_only=true");
  });

  it("enforces same-origin CSRF and UUID validation on inventory adjustments and preserves 409 details", async () => {
    const cookie = makeValidCookie();

    const csrfRejected = await handleInventoryAdjustPost(
      new Request(`http://localhost:3000/api/admin/inventory/${PRODUCT_ID}/adjust`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "https://evil.example",
          Host: "localhost:3000",
        },
        body: JSON.stringify({ reason: "RESTOCK", delta_qty: "5" }),
      }),
      PRODUCT_ID,
      cookie,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS },
    );
    expect(csrfRejected.status).toBe(403);

    const badUuid = await handleInventoryAdjustPost(
      new Request("http://localhost:3000/api/admin/inventory/not-a-uuid/adjust", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "http://localhost:3000",
          Host: "localhost:3000",
        },
        body: JSON.stringify({ reason: "RESTOCK", delta_qty: "5" }),
      }),
      "not-a-uuid",
      cookie,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS },
    );
    expect(badUuid.status).toBe(400);

    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          error: {
            code: "STOCK_BELOW_RESERVED",
            message: "Resulting on_hand_qty cannot be negative or below reserved_qty.",
            details: [{ product_id: PRODUCT_ID, reserved_qty: "3.000" }],
          },
        }),
        { status: 409, headers: { "Content-Type": "application/json" } },
      ),
    );

    const conflictResp = await handleInventoryAdjustPost(
      new Request(`http://localhost:3000/api/admin/inventory/${PRODUCT_ID}/adjust`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "http://localhost:3000",
          Host: "localhost:3000",
        },
        body: JSON.stringify({ reason: "DAMAGE", delta_qty: "-5" }),
      }),
      PRODUCT_ID,
      cookie,
      {
        apiBaseUrl: "http://localhost:8000",
        fetch: fetchMock,
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
      },
    );

    expect(conflictResp.status).toBe(409);
    const json = (await conflictResp.json()) as {
      error: { code: string; details: Array<{ reserved_qty: string }> };
    };
    expect(json.error.code).toBe("STOCK_BELOW_RESERVED");
    expect(json.error.details[0]?.reserved_qty).toBe("3.000");
  });

  it("validates movement reason filter and forwards GET movements", async () => {
    const cookie = makeValidCookie();

    const badReason = await handleInventoryMovementsGet(
      new Request(
        `http://localhost:3000/api/admin/inventory/${PRODUCT_ID}/movements?reason=BOGUS`,
      ),
      PRODUCT_ID,
      cookie,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS },
    );
    expect(badReason.status).toBe(422);

    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          items: [
            {
              id: "33333333-3333-3333-3333-333333333333",
              product_id: PRODUCT_ID,
              delta_qty: "5.000",
              reason: "RESTOCK",
              reference_id: null,
              note: "Delivery",
              actor_user_id: "22222222-2222-2222-2222-222222222222",
              created_at: "2026-12-03T12:00:00Z",
            },
          ],
          total: 1,
          limit: 10,
          offset: 0,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );

    const okResp = await handleInventoryMovementsGet(
      new Request(
        `http://localhost:3000/api/admin/inventory/${PRODUCT_ID}/movements?reason=RESTOCK&limit=10&offset=0`,
      ),
      PRODUCT_ID,
      cookie,
      {
        apiBaseUrl: "http://localhost:8000",
        fetch: fetchMock,
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
      },
    );

    expect(okResp.status).toBe(200);
    const body = (await okResp.json()) as { total: number; items: Array<{ reason: string }> };
    expect(body.total).toBe(1);
    expect(body.items[0]?.reason).toBe("RESTOCK");
  });

  it("enforces CSRF and CSV validation on bulk-import and forwards multipart uploads", async () => {
    const cookie = makeValidCookie();

    function makeMultipartRequest(form: FormData): Request {
      const req = new Request("http://localhost:3000/api/admin/inventory/bulk-import", {
        method: "POST",
        headers: {
          Origin: "http://localhost:3000",
          Host: "localhost:3000",
        },
      });
      Object.defineProperty(req, "formData", {
        value: async () => form,
      });
      return req;
    }

    const emptyForm = new FormData();
    emptyForm.append("file", new Blob([""], { type: "text/csv" }), "empty.csv");

    const emptyResp = await handleInventoryBulkImportPost(
      makeMultipartRequest(emptyForm),
      cookie,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS },
    );
    expect(emptyResp.status).toBe(422);

    const validForm = new FormData();
    validForm.append(
      "file",
      new Blob(["sku,counted_qty\nMILK-1L,18\n"], { type: "text/csv" }),
      "stock.csv",
    );

    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          batch_id: "44444444-4444-4444-4444-444444444444",
          processed_count: 1,
          adjusted_count: 1,
          items: [],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );

    const okResp = await handleInventoryBulkImportPost(
      makeMultipartRequest(validForm),
      cookie,
      {
        apiBaseUrl: "http://localhost:8000",
        fetch: fetchMock,
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
      },
    );

    expect(okResp.status).toBe(200);
    const json = (await okResp.json()) as { processed_count: number };
    expect(json.processed_count).toBe(1);
    const [, init] = fetchMock.mock.calls[0]!;
    expect(init?.body).toBeInstanceOf(FormData);
    expect((init?.headers as Record<string, string>)?.Authorization).toBe(
      "Bearer access-token-1",
    );
  });

  it("allows PICKER_STAFF read-only GET inventory and rejects adjust, movements, and bulk-import with 403", async () => {
    const pickerCookie = makeValidCookie(600, "PICKER_STAFF");
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(JSON.stringify({ items: [], total: 0, limit: 20, offset: 0 }), { status: 200 }),
    );

    const listResp = await handleInventoryListGet(
      new Request("http://localhost:3000/api/admin/inventory"),
      pickerCookie,
      {
        apiBaseUrl: "http://localhost:8000",
        fetch: fetchMock,
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
      },
    );
    expect(listResp.status).toBe(200);

    const adjustDenied = await handleInventoryAdjustPost(
      new Request(`http://localhost:3000/api/admin/inventory/${PRODUCT_ID}/adjust`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "http://localhost:3000",
          Host: "localhost:3000",
        },
        body: JSON.stringify({ reason: "RESTOCK", delta_qty: "5" }),
      }),
      PRODUCT_ID,
      pickerCookie,
      {
        apiBaseUrl: "http://localhost:8000",
        fetch: fetchMock,
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
      },
    );
    expect(adjustDenied.status).toBe(403);
    expect(adjustDenied.headers.get("Set-Cookie")).toBeNull();

    const movementsDenied = await handleInventoryMovementsGet(
      new Request(`http://localhost:3000/api/admin/inventory/${PRODUCT_ID}/movements`),
      PRODUCT_ID,
      pickerCookie,
      {
        apiBaseUrl: "http://localhost:8000",
        fetch: fetchMock,
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
      },
    );
    expect(movementsDenied.status).toBe(403);
    expect(movementsDenied.headers.get("Set-Cookie")).toBeNull();

    const form = new FormData();
    form.append("file", new Blob(["sku,counted_qty\nMILK-1L,10\n"], { type: "text/csv" }), "s.csv");
    const bulkReq = new Request("http://localhost:3000/api/admin/inventory/bulk-import", {
      method: "POST",
      headers: { Origin: "http://localhost:3000", Host: "localhost:3000" },
    });
    Object.defineProperty(bulkReq, "formData", { value: async () => form });
    const bulkDenied = await handleInventoryBulkImportPost(bulkReq, pickerCookie, {
      apiBaseUrl: "http://localhost:8000",
      fetch: fetchMock,
      keyring: TEST_KEYRING,
      isProduction: false,
      nowMs: NOW_MS,
    });
    expect(bulkDenied.status).toBe(403);
    expect(bulkDenied.headers.get("Set-Cookie")).toBeNull();
    // Backend was only contacted once for the GET /admin/inventory list
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // CUSTOMER role cookie is blocked before reaching backend and clears cookie
    const customerCookie = makeValidCookie(600, "CUSTOMER");
    const customerDenied = await handleInventoryListGet(
      new Request("http://localhost:3000/api/admin/inventory"),
      customerCookie,
      {
        apiBaseUrl: "http://localhost:8000",
        fetch: fetchMock,
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
      },
    );
    expect(customerDenied.status).toBe(403);
    expect(customerDenied.headers.get("Set-Cookie")).toContain("Max-Age=0");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("enforces manager role after refresh when an expired cookie omits sealed role", async () => {
    const expiredNoRoleCookie = makeValidCookie(10); // within 30s leeway, role omitted
    let adjustBackendCalls = 0;

    const fetchMock = vi.fn<typeof fetch>(async (input: RequestInfo | URL) => {
      const url = input instanceof Request ? input.url : String(input);
      if (url.endsWith("/api/v1/auth/refresh")) {
        return new Response(
          JSON.stringify({
            access_token: "refreshed-picker-at",
            refresh_token: "refreshed-picker-rt",
            token_type: "bearer",
            expires_in: 900,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/auth/me")) {
        return new Response(
          JSON.stringify({
            id: "22222222-2222-2222-2222-222222222222",
            email: "picker@grocerystore.ie",
            role: "PICKER_STAFF",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-03T10:00:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/adjust")) {
        adjustBackendCalls += 1;
      }
      return new Response("{}", { status: 404 });
    });

    const resp = await handleInventoryAdjustPost(
      new Request(`http://localhost:3000/api/admin/inventory/${PRODUCT_ID}/adjust`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "http://localhost:3000",
          Host: "localhost:3000",
        },
        body: JSON.stringify({ reason: "RESTOCK", delta_qty: "5" }),
      }),
      PRODUCT_ID,
      expiredNoRoleCookie,
      {
        apiBaseUrl: "http://localhost:8000",
        fetch: fetchMock,
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
      },
    );

    expect(resp.status).toBe(403);
    const body = (await resp.json()) as { error: { code: string } };
    expect(body.error.code).toBe("INSUFFICIENT_PERMISSIONS");
    expect(adjustBackendCalls).toBe(0);
    // Refreshed session cookie is preserved (not cleared) for valid PICKER_STAFF user
    expect(resp.headers.get("Set-Cookie")).toBeTruthy();
    expect(resp.headers.get("Set-Cookie")).not.toContain("Max-Age=0");
  });

  it("exports stock-take CSV for managers, blocks PICKER_STAFF with 403, and forwards trusted proxy client IP", async () => {
    const pickerCookie = makeValidCookie(600, "PICKER_STAFF");
    const managerCookie = makeValidCookie(600, "STORE_MANAGER");

    const pickerExportResp = await handleInventoryExportGet(
      new Request("http://localhost:3000/api/admin/inventory/export?low_stock_only=true"),
      pickerCookie,
      {
        apiBaseUrl: "http://localhost:8000",
        fetch: vi.fn(),
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
      },
    );
    expect(pickerExportResp.status).toBe(403);

    const exportFetch = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response("sku,counted_qty,low_stock_threshold,reason,note\nMILK-1L,10.000,5.000,STOCK_TAKE,\n", {
        status: 200,
        headers: { "Content-Type": "text/csv; charset=utf-8" },
      }),
    );

    const exportResp = await handleInventoryExportGet(
      new Request("http://localhost:3000/api/admin/inventory/export?q=MILK&low_stock_only=true"),
      managerCookie,
      {
        apiBaseUrl: "http://localhost:8000",
        fetch: exportFetch,
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
      },
    );
    expect(exportResp.status).toBe(200);
    expect(exportResp.headers.get("Content-Type")).toContain("text/csv");
    expect(exportResp.headers.get("Content-Disposition")).toContain("inventory-stock-take.csv");
    expect(await exportResp.text()).toContain("MILK-1L,10.000,5.000,STOCK_TAKE,");
    const exportedUrl = String(exportFetch.mock.calls[0]?.[0]);
    expect(exportedUrl).toContain("/api/v1/admin/inventory/export");
    expect(exportedUrl).toContain("q=MILK");
    expect(exportedUrl).toContain("low_stock_only=true");

    // Oversized export 422 JSON error envelope is preserved cleanly by the BFF
    const oversizedFetch = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          error: {
            code: "INVENTORY_EXPORT_TOO_LARGE",
            message: "Export matches 10001 SKUs, which exceeds the 10,000-row export limit.",
            details: [{ total: 10001, max_rows: 10000 }],
          },
        }),
        { status: 422, headers: { "Content-Type": "application/json" } },
      ),
    );
    const oversizedResp = await handleInventoryExportGet(
      new Request("http://localhost:3000/api/admin/inventory/export"),
      managerCookie,
      {
        apiBaseUrl: "http://localhost:8000",
        fetch: oversizedFetch,
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
      },
    );
    expect(oversizedResp.status).toBe(422);
    const oversizedJson = (await oversizedResp.json()) as {
      error: { code: string; details: Array<{ total: number; max_rows: number }> };
    };
    expect(oversizedJson.error.code).toBe("INVENTORY_EXPORT_TOO_LARGE");
    expect(oversizedJson.error.details).toEqual([{ total: 10001, max_rows: 10000 }]);

    // Trusted proxy client IP headers forwarded on adjust and bulk-import
    const adjustFetch = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          item: {
            product_id: PRODUCT_ID,
            sku: "MILK-1L",
            barcode: null,
            product_name: "Whole Milk 1L",
            pricing_unit: "UNIT",
            unit_display_label: "1L",
            is_active: true,
            on_hand_qty: "12.000",
            reserved_qty: "0.000",
            available_qty: "12.000",
            low_stock_threshold: "5.000",
            in_stock: true,
            low_stock: false,
            version: 2,
            updated_at: "2026-12-03T12:05:00Z",
          },
          movement: null,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    const adjustResp = await handleInventoryAdjustPost(
      new Request(`http://localhost:3000/api/admin/inventory/${PRODUCT_ID}/adjust`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "http://localhost:3000",
          Host: "localhost:3000",
          "X-Forwarded-For": "198.51.100.24",
        },
        body: JSON.stringify({ low_stock_threshold: "5", expected_version: 1 }),
      }),
      PRODUCT_ID,
      managerCookie,
      {
        apiBaseUrl: "http://localhost:8000",
        fetch: adjustFetch,
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
        trustProxyHeaders: true,
        trustedProxyHosts: "localhost:3000",
      },
    );
    expect(adjustResp.status).toBe(200);
    const adjustReq = adjustFetch.mock.calls[0]?.[0] as Request;
    expect(adjustReq.headers.get("x-forwarded-for")).toBe("198.51.100.24");
  });
});
