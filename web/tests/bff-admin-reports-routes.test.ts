import { describe, expect, it, vi } from "vitest";
import { getSessionCookieName, sealSessionCookie } from "@/lib/auth/session";
import {
  handleDailySalesReportGet,
  handleLowStockReportGet,
  handleReconciliationReportGet,
  handleVatSummaryReportGet,
} from "@/lib/reports/bff-handlers";

const TEST_KEYRING = {
  activeVersion: "v1",
  keys: { v1: "test-web-session-secret-at-least-32-chars!!" },
};

const NOW_MS = Date.UTC(2026, 11, 7, 12, 0, 0);
const NOW_SEC = Math.floor(NOW_MS / 1000);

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

describe("BFF admin reports handlers", () => {
  it("returns 401 and clears cookie when unauthenticated on low-stock report", async () => {
    const response = await handleLowStockReportGet(
      new Request("http://localhost:3000/api/admin/reports/low-stock"),
      undefined,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS },
    );

    expect(response.status).toBe(401);
    expect(response.headers.get("Set-Cookie")).toContain(`${getSessionCookieName(false)}=`);
    expect(response.headers.get("Set-Cookie")).toContain("Max-Age=0");
  });

  it("returns 403 ADMIN_ROLE_REQUIRED and clears cookie when CUSTOMER calls low-stock report", async () => {
    const customerCookie = makeCookie(600, "CUSTOMER");
    const fetchMock = vi.fn<typeof fetch>();

    const response = await handleLowStockReportGet(
      new Request("http://localhost:3000/api/admin/reports/low-stock"),
      customerCookie,
      {
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
        fetch: fetchMock,
      },
    );

    expect(response.status).toBe(403);
    const body = (await response.json()) as { error: { code: string } };
    expect(body.error.code).toBe("ADMIN_ROLE_REQUIRED");
    expect(response.headers.get("Set-Cookie")).toContain("Max-Age=0");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("returns 403 INSUFFICIENT_PERMISSIONS and preserves cookie when PICKER_STAFF calls reports", async () => {
    const pickerCookie = makeCookie(600, "PICKER_STAFF");
    const fetchMock = vi.fn<typeof fetch>();

    for (const response of [
      await handleLowStockReportGet(
        new Request("http://localhost:3000/api/admin/reports/low-stock"),
        pickerCookie,
        { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
      ),
      await handleDailySalesReportGet(
        new Request("http://localhost:3000/api/admin/reports/daily-sales"),
        pickerCookie,
        { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
      ),
      await handleVatSummaryReportGet(
        new Request("http://localhost:3000/api/admin/reports/vat-summary"),
        pickerCookie,
        { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
      ),
      await handleReconciliationReportGet(
        new Request("http://localhost:3000/api/admin/reports/reconciliation"),
        pickerCookie,
        { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
      ),
    ]) {
      expect(response.status).toBe(403);
      const body = (await response.json()) as { error: { code: string } };
      expect(body.error.code).toBe("INSUFFICIENT_PERMISSIONS");
      expect(response.headers.get("Set-Cookie")).toBeNull();
    }
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rejects invalid output format with 422 INVALID_REPORT_FORMAT", async () => {
    const managerCookie = makeCookie(600, "STORE_MANAGER");
    const fetchMock = vi.fn<typeof fetch>();

    const response = await handleLowStockReportGet(
      new Request("http://localhost:3000/api/admin/reports/low-stock?format=xlsx"),
      managerCookie,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
    );

    expect(response.status).toBe(422);
    const body = (await response.json()) as { error: { code: string } };
    expect(body.error.code).toBe("INVALID_REPORT_FORMAT");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rotates expired access token and forwards low-stock filters for STORE_MANAGER", async () => {
    const expiredCookie = makeCookie(-15, "STORE_MANAGER");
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
              id: "22222222-2222-2222-2222-222222222222",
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
            id: "22222222-2222-2222-2222-222222222222",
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
            summary: {
              total_low_stock: 1,
              active_low_stock_count: 1,
              inactive_low_stock_count: 0,
              out_of_stock_count: 1,
            },
            items: [
              {
                product_id: "11111111-1111-1111-1111-111111111111",
                sku: "MILK-1L",
                barcode: "539000100001",
                product_name: "Whole Milk 1L",
                category_id: "33333333-3333-3333-3333-333333333333",
                category_name: "Dairy",
                pricing_unit: "UNIT",
                unit_display_label: "1L",
                is_active: true,
                on_hand_qty: "0.000",
                reserved_qty: "0.000",
                available_qty: "0.000",
                low_stock_threshold: "5.000",
                shortfall_qty: "5.000",
                in_stock: false,
                updated_at: "2026-12-07T11:00:00Z",
              },
            ],
            total: 1,
            limit: 25,
            offset: 0,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );

    const response = await handleLowStockReportGet(
      new Request(
        "http://localhost:3000/api/admin/reports/low-stock?q=milk&out_of_stock_only=true&include_inactive=false&limit=25&offset=0",
      ),
      expiredCookie,
      {
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
        apiBaseUrl: "http://127.0.0.1:8000",
        fetch: fetchMock,
      },
    );

    expect(response.status).toBe(200);
    expect(response.headers.get("Set-Cookie")).toContain(`${getSessionCookieName(false)}=`);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    const reportCall = fetchMock.mock.calls[2];
    const requestedUrl =
      reportCall?.[0] instanceof Request ? reportCall[0].url : String(reportCall?.[0]);
    expect(requestedUrl).toContain("/api/v1/admin/reports/low-stock");
    expect(requestedUrl).toContain("q=milk");
    expect(requestedUrl).toContain("out_of_stock_only=true");
  });

  it("forwards low-stock CSV export headers and relays 422 REPORT_EXPORT_TOO_LARGE", async () => {
    const adminCookie = makeCookie(600, "ADMIN");
    const csvFetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response("sku,product_name\r\nMILK-1L,Whole Milk 1L\r\n", {
        status: 200,
        headers: {
          "Content-Type": "text/csv; charset=utf-8",
          "Content-Disposition": 'attachment; filename="low-stock-report.csv"',
        },
      }),
    );

    const csvResponse = await handleLowStockReportGet(
      new Request(
        "http://localhost:3000/api/admin/reports/low-stock?format=csv&out_of_stock_only=true",
      ),
      adminCookie,
      {
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
        apiBaseUrl: "http://127.0.0.1:8000",
        fetch: csvFetchMock,
      },
    );

    expect(csvResponse.status).toBe(200);
    expect(csvResponse.headers.get("Content-Type")).toContain("text/csv");
    expect(csvResponse.headers.get("Content-Disposition")).toContain("low-stock-report.csv");
    expect(await csvResponse.text()).toContain("MILK-1L,Whole Milk 1L");

    const errorFetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          error: {
            code: "REPORT_EXPORT_TOO_LARGE",
            message: "Filtered export contains too many rows.",
            details: [{ total: 10001, max_rows: 10000 }],
          },
        }),
        { status: 422, headers: { "Content-Type": "application/json" } },
      ),
    );

    const errorResponse = await handleLowStockReportGet(
      new Request("http://localhost:3000/api/admin/reports/low-stock?format=csv"),
      adminCookie,
      {
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
        apiBaseUrl: "http://127.0.0.1:8000",
        fetch: errorFetchMock,
      },
    );

    expect(errorResponse.status).toBe(422);
    const body = (await errorResponse.json()) as { error: { code: string } };
    expect(body.error.code).toBe("REPORT_EXPORT_TOO_LARGE");
  });

  it("validates dates and forwards daily-sales query parameters", async () => {
    const managerCookie = makeCookie(600, "STORE_MANAGER");
    const badFetchMock = vi.fn<typeof fetch>();

    const invalidDateResponse = await handleDailySalesReportGet(
      new Request("http://localhost:3000/api/admin/reports/daily-sales?from=2026-02-30"),
      managerCookie,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: badFetchMock },
    );
    expect(invalidDateResponse.status).toBe(422);
    const invalidBody = (await invalidDateResponse.json()) as { error: { code: string } };
    expect(invalidBody.error.code).toBe("INVALID_DATE_RANGE");
    expect(badFetchMock).not.toHaveBeenCalled();

    const okFetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          date_from: "2026-12-01",
          date_to: "2026-12-07",
          timezone: "UTC",
          totals: {
            order_count: 3,
            cancelled_order_count: 0,
            merchandise_gross_incl_vat: "45.00",
            discount_total: "2.00",
            delivery_fee_total: "4.99",
            deposit_total: "0.75",
            vat_total: "3.45",
            gross_sales_incl_vat: "48.74",
            refund_count: 1,
            refunded_total: "4.00",
            net_sales_incl_vat: "44.74",
          },
          rows: [],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );

    const okResponse = await handleDailySalesReportGet(
      new Request("http://localhost:3000/api/admin/reports/daily-sales?from=2026-12-01&to=2026-12-07"),
      managerCookie,
      {
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
        apiBaseUrl: "http://127.0.0.1:8000",
        fetch: okFetchMock,
      },
    );
    expect(okResponse.status).toBe(200);
    const okBody = (await okResponse.json()) as { totals: { net_sales_incl_vat: string } };
    expect(okBody.totals.net_sales_incl_vat).toBe("44.74");
  });

  it("forwards VAT summary JSON and CSV exports for STORE_MANAGER", async () => {
    const managerCookie = makeCookie(600, "STORE_MANAGER");
    const jsonFetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          date_from: "2026-12-01",
          date_to: "2026-12-07",
          timezone: "UTC",
          buckets: [
            {
              bucket_code: "STANDARD_23",
              bucket_label: "Merchandise — Standard 23%",
              vat_rate: "0.2300",
              order_count: 2,
              line_count: 4,
              gross_incl_vat: "24.60",
              net_excl_vat: "20.00",
              vat_amount: "4.60",
            },
          ],
          totals: {
            settled_order_count: 2,
            cancelled_settled_order_count: 0,
            merchandise_net_incl_vat: "24.60",
            delivery_fee_incl_vat: "4.99",
            drs_deposit_total: "0.30",
            net_excl_vat_total: "25.29",
            vat_total: "4.60",
            gross_orders_total: "29.89",
            refunded_total: "0.00",
            net_settled_after_refunds: "29.89",
          },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );

    const jsonRes = await handleVatSummaryReportGet(
      new Request("http://localhost:3000/api/admin/reports/vat-summary?from=2026-12-01&to=2026-12-07"),
      managerCookie,
      {
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
        apiBaseUrl: "http://127.0.0.1:8000",
        fetch: jsonFetchMock,
      },
    );
    expect(jsonRes.status).toBe(200);
    const jsonBody = (await jsonRes.json()) as { buckets: Array<{ bucket_code: string }> };
    expect(jsonBody.buckets[0]?.bucket_code).toBe("STANDARD_23");

    const csvFetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response("date_from,date_to,bucket_code\r\n2026-12-01,2026-12-07,STANDARD_23\r\n", {
        status: 200,
        headers: {
          "Content-Type": "text/csv; charset=utf-8",
          "Content-Disposition":
            'attachment; filename="irish-vat-summary-2026-12-01-to-2026-12-07.csv"',
        },
      }),
    );

    const csvRes = await handleVatSummaryReportGet(
      new Request(
        "http://localhost:3000/api/admin/reports/vat-summary?from=2026-12-01&to=2026-12-07&format=csv",
      ),
      managerCookie,
      {
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
        apiBaseUrl: "http://127.0.0.1:8000",
        fetch: csvFetchMock,
      },
    );
    expect(csvRes.status).toBe(200);
    expect(csvRes.headers.get("Content-Disposition")).toContain(
      "irish-vat-summary-2026-12-01-to-2026-12-07.csv",
    );
  });

  it("validates status filter and forwards Stripe reconciliation runs", async () => {
    const managerCookie = makeCookie(600, "STORE_MANAGER");
    const badFetchMock = vi.fn<typeof fetch>();

    const invalidStatusResponse = await handleReconciliationReportGet(
      new Request("http://localhost:3000/api/admin/reports/reconciliation?status=BOGUS"),
      managerCookie,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: badFetchMock },
    );
    expect(invalidStatusResponse.status).toBe(422);
    const badBody = (await invalidStatusResponse.json()) as { error: { code: string } };
    expect(badBody.error.code).toBe("INVALID_RECONCILIATION_STATUS");
    expect(badFetchMock).not.toHaveBeenCalled();

    const okFetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          items: [
            {
              id: "99999999-9999-9999-9999-999999999999",
              period_start: "2026-12-06T00:00:00Z",
              period_end: "2026-12-06T23:59:59Z",
              stripe_net_eur: "120.50",
              ledger_net_eur: "120.50",
              discrepancy_count: 0,
              discrepancies: [],
              summary: {},
              status: "MATCHED",
              error_message: null,
              started_at: "2026-12-07T01:00:00Z",
              completed_at: "2026-12-07T01:00:02Z",
              created_at: "2026-12-07T01:00:00Z",
            },
          ],
          total: 1,
          limit: 20,
          offset: 0,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );

    const okRes = await handleReconciliationReportGet(
      new Request(
        "http://localhost:3000/api/admin/reports/reconciliation?status=mismatch_found&limit=20&offset=0",
      ),
      managerCookie,
      {
        keyring: TEST_KEYRING,
        isProduction: false,
        nowMs: NOW_MS,
        apiBaseUrl: "http://127.0.0.1:8000",
        fetch: okFetchMock,
      },
    );
    expect(okRes.status).toBe(200);
    const firstCall = okFetchMock.mock.calls[0];
    const urlCalled = firstCall?.[0] instanceof Request ? firstCall[0].url : String(firstCall?.[0]);
    expect(urlCalled).toContain("status=MISMATCH_FOUND");
  });
});
