import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import AdminReportsPage from "@/app/(admin)/admin/reports/page";
import { AdminReportsWorkspace } from "@/components/admin/reports/admin-reports-workspace";
import { MANAGER_ROLES, type AuthenticatedUser, type UserRole } from "@/lib/auth/roles";
import type {
  DailySalesReportResponse,
  LowStockReportResponse,
  ReconciliationRunListResponse,
  VatSummaryReportResponse,
} from "@/lib/reports/types";

const redirectMock = vi.fn((target: string) => {
  throw new Error(`NEXT_REDIRECT:${target}`);
});
const replaceMock = vi.fn();
const pushMock = vi.fn();
const refreshMock = vi.fn();
const mockRouter = {
  push: pushMock,
  replace: replaceMock,
  refresh: refreshMock,
};
const getAdminSessionUserMock = vi.fn();

vi.mock("next/navigation", () => ({
  redirect: (target: string) => redirectMock(target),
  usePathname: () => "/admin/reports",
  useRouter: () => mockRouter,
}));

vi.mock("@/lib/auth/server-session", () => ({
  getAdminSessionUser: (options?: { allowedRoles?: ReadonlySet<UserRole> }) =>
    getAdminSessionUserMock(options),
}));

const MANAGER_USER: AuthenticatedUser = {
  id: "44444444-4444-4444-4444-444444444444",
  email: "manager@grocerystore.ie",
  role: "STORE_MANAGER",
  is_active: true,
  email_verified_at: null,
  created_at: "2026-12-01T10:00:00Z",
};

const LOW_STOCK_PAYLOAD: LowStockReportResponse = {
  summary: {
    total_low_stock: 3,
    active_low_stock_count: 2,
    inactive_low_stock_count: 1,
    out_of_stock_count: 1,
  },
  items: [
    {
      product_id: "11111111-1111-1111-1111-111111111111",
      sku: "MILK-1L",
      barcode: "539000100001",
      product_name: "Whole Milk 1L",
      category_id: "55555555-5555-5555-5555-555555555555",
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
      updated_at: "2026-12-07T10:00:00Z",
    },
  ],
  total: 1,
  limit: 25,
  offset: 0,
};

const DAILY_SALES_PAYLOAD: DailySalesReportResponse = {
  date_from: "2026-12-01",
  date_to: "2026-12-07",
  timezone: "UTC",
  totals: {
    order_count: 4,
    cancelled_order_count: 1,
    merchandise_gross_incl_vat: "92.00",
    discount_total: "4.00",
    delivery_fee_total: "4.99",
    deposit_total: "0.60",
    vat_total: "8.25",
    gross_sales_incl_vat: "93.59",
    refund_count: 1,
    refunded_total: "5.00",
    net_sales_incl_vat: "88.59",
  },
  rows: [
    {
      date: "2026-12-07",
      order_count: 4,
      cancelled_order_count: 1,
      merchandise_gross_incl_vat: "92.00",
      discount_total: "4.00",
      delivery_fee_total: "4.99",
      deposit_total: "0.60",
      vat_total: "8.25",
      gross_sales_incl_vat: "93.59",
      refund_count: 1,
      refunded_total: "5.00",
      net_sales_incl_vat: "88.59",
    },
  ],
};

const VAT_SUMMARY_PAYLOAD: VatSummaryReportResponse = {
  date_from: "2026-12-01",
  date_to: "2026-12-07",
  timezone: "UTC",
  buckets: [
    {
      bucket_code: "STANDARD_23",
      bucket_label: "Merchandise — Standard 23%",
      vat_rate: "0.2300",
      order_count: 4,
      line_count: 6,
      gross_incl_vat: "44.00",
      net_excl_vat: "35.75",
      vat_amount: "8.25",
    },
    {
      bucket_code: "DRS_DEPOSIT",
      bucket_label: "Irish DRS Deposit (0% VAT)",
      vat_rate: "0.0000",
      order_count: 2,
      line_count: 2,
      gross_incl_vat: "0.60",
      net_excl_vat: "0.60",
      vat_amount: "0.00",
    },
  ],
  totals: {
    settled_order_count: 4,
    cancelled_settled_order_count: 1,
    merchandise_net_incl_vat: "88.00",
    delivery_fee_incl_vat: "4.99",
    drs_deposit_total: "0.60",
    net_excl_vat_total: "85.34",
    vat_total: "8.25",
    gross_orders_total: "93.59",
    refunded_total: "5.00",
    net_settled_after_refunds: "88.59",
  },
};

const RECONCILIATION_PAYLOAD: ReconciliationRunListResponse = {
  items: [
    {
      id: "88888888-8888-8888-8888-888888888888",
      period_start: "2026-12-06T00:00:00Z",
      period_end: "2026-12-06T23:59:59Z",
      stripe_net_eur: "88.59",
      ledger_net_eur: "88.59",
      discrepancy_count: 0,
      discrepancies: [],
      summary: {},
      status: "MATCHED",
      error_message: null,
      started_at: "2026-12-07T01:00:00Z",
      completed_at: "2026-12-07T01:00:03Z",
      created_at: "2026-12-07T01:00:00Z",
    },
  ],
  total: 1,
  limit: 20,
  offset: 0,
};

describe("AdminReportsPage and AdminReportsWorkspace", () => {
  beforeEach(() => {
    redirectMock.mockClear();
    replaceMock.mockReset();
    getAdminSessionUserMock.mockReset();
    vi.restoreAllMocks();
  });

  it("redirects unauthenticated visitors to /admin/login?next=/admin/reports", async () => {
    getAdminSessionUserMock.mockResolvedValue({ status: "unauthenticated" });

    await expect(AdminReportsPage()).rejects.toThrow(
      "NEXT_REDIRECT:/admin/login?next=%2Fadmin%2Freports",
    );
    expect(getAdminSessionUserMock).toHaveBeenCalledWith({ allowedRoles: MANAGER_ROLES });
  });

  it("denies PICKER_STAFF on /admin/reports", async () => {
    getAdminSessionUserMock.mockResolvedValue({
      status: "forbidden",
      code: "INSUFFICIENT_PERMISSIONS",
      user: { ...MANAGER_USER, role: "PICKER_STAFF" },
    });

    render(await AdminReportsPage());
    expect(screen.getByRole("heading", { name: /access denied/i })).toBeInTheDocument();
  });

  it("renders Operational Reports heading for STORE_MANAGER", async () => {
    getAdminSessionUserMock.mockResolvedValue({
      status: "authenticated",
      user: MANAGER_USER,
    });
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify(LOW_STOCK_PAYLOAD), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    render(await AdminReportsPage());
    expect(screen.getByRole("heading", { name: /operational reports/i })).toBeInTheDocument();
    expect(await screen.findByText("Whole Milk 1L")).toBeInTheDocument();
  });

  it("supports Low Stock search, filters, Restock link, CSV error/success, and tab switches", async () => {
    const user = userEvent.setup();
    const createObjectUrlSpy = vi.fn(() => "blob:report-csv");
    const revokeObjectUrlSpy = vi.fn();
    vi.stubGlobal("URL", {
      ...URL,
      createObjectURL: createObjectUrlSpy,
      revokeObjectURL: revokeObjectUrlSpy,
    });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input instanceof Request ? input.url : "";
      if (url.includes("/api/admin/reports/low-stock") && url.includes("format=csv")) {
        if (url.includes("out_of_stock_only=true")) {
          return new Response(
            JSON.stringify({
              error: {
                code: "REPORT_EXPORT_TOO_LARGE",
                message: "Export exceeds limit.",
                details: [{ total: 10001, max_rows: 10000 }],
              },
            }),
            { status: 422, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response("sku,product_name\r\nMILK-1L,Whole Milk 1L\r\n", {
          status: 200,
          headers: {
            "Content-Type": "text/csv; charset=utf-8",
            "Content-Disposition": 'attachment; filename="low-stock-report.csv"',
          },
        });
      }
      if (url.includes("/api/admin/reports/low-stock")) {
        return new Response(JSON.stringify(LOW_STOCK_PAYLOAD), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/admin/reports/daily-sales")) {
        return new Response(JSON.stringify(DAILY_SALES_PAYLOAD), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/admin/reports/vat-summary") && url.includes("format=csv")) {
        return new Response("bucket_code,vat_amount_eur\r\nSTANDARD_23,8.25\r\n", {
          status: 200,
          headers: {
            "Content-Type": "text/csv; charset=utf-8",
            "Content-Disposition": 'attachment; filename="irish-vat-summary.csv"',
          },
        });
      }
      if (url.includes("/api/admin/reports/vat-summary")) {
        return new Response(JSON.stringify(VAT_SUMMARY_PAYLOAD), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/admin/reports/reconciliation")) {
        return new Response(JSON.stringify(RECONCILIATION_PAYLOAD), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response("{}", { status: 404 });
    });

    render(<AdminReportsWorkspace user={MANAGER_USER} />);

    expect(await screen.findByText("Whole Milk 1L")).toBeInTheDocument();
    expect(screen.getByText("Total Low Stock")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Restock in Inventory" })).toHaveAttribute(
      "href",
      "/admin/inventory",
    );

    // Filter + trigger 422 CSV export error banner
    await user.click(screen.getByLabelText("Out of stock only"));
    await user.click(screen.getByRole("button", { name: "Export Low-Stock CSV" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/Export exceeds limit/i);

    // Clear filters + download CSV cleanly
    await user.click(screen.getByRole("button", { name: "Clear filters" }));
    await user.click(screen.getByRole("button", { name: "Export Low-Stock CSV" }));
    await waitFor(() => expect(createObjectUrlSpy).toHaveBeenCalledTimes(1));

    // Daily Sales tab
    await user.click(screen.getByRole("tab", { name: "Daily Sales" }));
    await waitFor(() => expect(screen.getAllByText("€88.59").length).toBeGreaterThanOrEqual(1));
    await user.clear(screen.getByLabelText("From (UTC)"));
    await user.type(screen.getByLabelText("From (UTC)"), "2026-12-02");
    await user.click(screen.getByRole("button", { name: "Apply Range" }));
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(([url]) =>
          String(url).includes("/api/admin/reports/daily-sales?from=2026-12-02"),
        ),
      ).toBe(true),
    );

    // Irish VAT & DRS tab
    await user.click(screen.getByRole("tab", { name: "Irish VAT & DRS" }));
    expect(await screen.findByText("Merchandise — Standard 23%")).toBeInTheDocument();
    expect(screen.getByText("Irish DRS Deposit (0% VAT)")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Export VAT Summary CSV" }));
    await waitFor(() => expect(createObjectUrlSpy).toHaveBeenCalledTimes(2));

    // Reconciliation tab
    await user.click(screen.getByRole("tab", { name: "Reconciliation" }));
    const reconTable = await screen.findByRole("table");
    expect(within(reconTable).getByText("MATCHED")).toBeInTheDocument();
    await user.selectOptions(
      screen.getByLabelText("Filter by reconciliation status"),
      "MISMATCH_FOUND",
    );
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(([url]) =>
          String(url).includes(
            "/api/admin/reports/reconciliation?limit=20&offset=0&status=MISMATCH_FOUND",
          ),
        ),
      ).toBe(true),
    );
  });

  it("redirects to /admin/login?reason=session_expired when reports BFF returns 401", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ error: { code: "UNAUTHENTICATED", message: "Expired" } }), {
        status: 401,
        headers: { "Content-Type": "application/json" },
      }),
    );

    render(<AdminReportsWorkspace user={MANAGER_USER} />);

    await waitFor(() =>
      expect(replaceMock).toHaveBeenCalledWith("/admin/login?reason=session_expired"),
    );
  });
});
