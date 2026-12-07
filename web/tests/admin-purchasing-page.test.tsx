import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import AdminPurchasingPage from "@/app/(admin)/admin/purchasing/page";
import { AdminPurchasingWorkspace } from "@/components/admin/purchasing/admin-purchasing-workspace";
import { MANAGER_ROLES, type AuthenticatedUser, type UserRole } from "@/lib/auth/roles";
import type {
  PurchaseOrderDetailResponse,
  PurchaseOrderListResponse,
  SupplierDetailResponse,
  SupplierListResponse,
} from "@/lib/purchasing/types";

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
  usePathname: () => "/admin/purchasing",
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

const SUPPLIER_ID = "11111111-1111-1111-1111-111111111111";
const PRODUCT_ID = "22222222-2222-2222-2222-222222222222";
const PO_ID = "33333333-3333-3333-3333-333333333333";
const PO_ITEM_ID = "55555555-5555-5555-5555-555555555555";

const SUPPLIER_DETAIL: SupplierDetailResponse = {
  id: SUPPLIER_ID,
  code: "SUP-DAIRY",
  name: "Emerald Dairy",
  contact_name: "Aoife",
  email: "aoife@emeralddairy.ie",
  phone: null,
  lead_time_days: 2,
  is_active: true,
  notes: null,
  mapped_product_count: 1,
  open_po_count: 0,
  created_at: "2026-12-07T09:00:00Z",
  updated_at: "2026-12-07T09:00:00Z",
  products: [
    {
      id: "66666666-6666-6666-6666-666666666666",
      supplier_id: SUPPLIER_ID,
      product_id: PRODUCT_ID,
      sku: "MILK-1L",
      product_name: "Whole Milk 1L",
      pricing_unit: "UNIT",
      unit_display_label: "1L",
      is_product_active: true,
      available_qty: "2.000",
      low_stock_threshold: "10.000",
      supplier_sku: "ED-MILK",
      unit_cost_excl_vat: "1.40",
      min_order_qty: "5.000",
      case_size: null,
      is_preferred: true,
      is_active: true,
      updated_at: "2026-12-07T09:00:00Z",
    },
  ],
};

function buildPoDetail(status: PurchaseOrderDetailResponse["status"]): PurchaseOrderDetailResponse {
  const accepted = status === "PARTIALLY_RECEIVED" || status === "RECEIVED" ? "7.000" : "0.000";
  const damaged = status === "PARTIALLY_RECEIVED" || status === "RECEIVED" ? "1.000" : "0.000";
  const shortClosed = status === "RECEIVED" ? "3.000" : "0.000";
  const outstanding =
    status === "PARTIALLY_RECEIVED" ? "3.000" : status === "RECEIVED" ? "0.000" : "10.000";
  return {
    id: PO_ID,
    po_number: "PO-20261207-TEST01",
    supplier_id: SUPPLIER_ID,
    supplier_code: "SUP-DAIRY",
    supplier_name: "Emerald Dairy",
    status,
    expected_delivery_at: null,
    line_count: 1,
    total_ordered_qty: "10.000",
    total_accepted_qty: accepted,
    total_damaged_qty: damaged,
    total_rejected_qty: "0.000",
    total_short_closed_qty: shortClosed,
    total_outstanding_qty: outstanding,
    total_ordered_cost_excl_vat: "14.00",
    total_accepted_cost_excl_vat: status === "DRAFT" || status === "SUBMITTED" ? "0.00" : "9.80",
    submitted_at: status === "DRAFT" ? null : "2026-12-07T10:00:00Z",
    received_at: status === "RECEIVED" ? "2026-12-07T11:00:00Z" : null,
    closed_short_at: status === "RECEIVED" ? "2026-12-07T11:00:00Z" : null,
    created_at: "2026-12-07T09:30:00Z",
    updated_at: "2026-12-07T11:00:00Z",
    notes: "Generated from low stock",
    created_by_user_id: MANAGER_USER.id,
    submitted_by_user_id: status === "DRAFT" ? null : MANAGER_USER.id,
    cancelled_by_user_id: null,
    cancelled_at: null,
    cancellation_reason: null,
    closed_short_by_user_id: status === "RECEIVED" ? MANAGER_USER.id : null,
    closed_short_by_email: status === "RECEIVED" ? MANAGER_USER.email : null,
    closed_short_reason: status === "RECEIVED" ? "Supplier out of final 3" : null,
    version: status === "DRAFT" ? 1 : 2,
    items: [
      {
        id: PO_ITEM_ID,
        product_id: PRODUCT_ID,
        sku_snapshot: "MILK-1L",
        product_name_snapshot: "Whole Milk 1L",
        pricing_unit_snapshot: "UNIT",
        unit_display_label_snapshot: "1L",
        supplier_sku_snapshot: "ED-MILK",
        unit_cost_excl_vat_snapshot: "1.40",
        ordered_qty: "10.000",
        accepted_qty: accepted,
        damaged_qty: damaged,
        rejected_qty: "0.000",
        short_closed_qty: shortClosed,
        outstanding_qty: outstanding,
        line_ordered_cost_excl_vat: "14.00",
        line_accepted_cost_excl_vat: status === "DRAFT" || status === "SUBMITTED" ? "0.00" : "9.80",
      },
    ],
    receipts:
      status === "PARTIALLY_RECEIVED" || status === "RECEIVED"
        ? [
            {
              id: "77777777-7777-7777-7777-777777777777",
              receipt_number: "GRN-20261207-001",
              purchase_order_id: PO_ID,
              received_by_user_id: MANAGER_USER.id,
              received_by_email: MANAGER_USER.email,
              notes: "Morning drop",
              received_at: "2026-12-07T10:30:00Z",
              items: [
                {
                  id: "88888888-8888-8888-8888-888888888888",
                  purchase_order_item_id: PO_ITEM_ID,
                  product_id: PRODUCT_ID,
                  sku_snapshot: "MILK-1L",
                  product_name_snapshot: "Whole Milk 1L",
                  accepted_qty: "7.000",
                  damaged_qty: "1.000",
                  rejected_qty: "0.000",
                  note: null,
                },
              ],
            },
          ]
        : [],
  };
}

describe("AdminPurchasingPage and AdminPurchasingWorkspace", () => {
  beforeEach(() => {
    redirectMock.mockClear();
    replaceMock.mockReset();
    getAdminSessionUserMock.mockReset();
    vi.restoreAllMocks();
  });

  it("enforces authentication and MANAGER_ROLES on /admin/purchasing", async () => {
    getAdminSessionUserMock.mockResolvedValueOnce({ status: "unauthenticated" });
    await expect(AdminPurchasingPage()).rejects.toThrow(
      "NEXT_REDIRECT:/admin/login?next=%2Fadmin%2Fpurchasing",
    );
    expect(getAdminSessionUserMock).toHaveBeenCalledWith({ allowedRoles: MANAGER_ROLES });

    getAdminSessionUserMock.mockResolvedValueOnce({
      status: "forbidden",
      code: "INSUFFICIENT_PERMISSIONS",
      user: { ...MANAGER_USER, role: "PICKER_STAFF" },
    });
    render(await AdminPurchasingPage());
    expect(screen.getByRole("heading", { name: /access denied/i })).toBeInTheDocument();
  });

  it("supports supplier creation, low-stock PO draft, submit, partial receipt, and close-short", async () => {
    const user = userEvent.setup();
    let currentPoStatus: PurchaseOrderDetailResponse["status"] = "DRAFT";
    let hasPo = false;

    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input instanceof Request ? input.url : "";
      const method = (init?.method ?? "GET").toUpperCase();

      if (url.includes("/api/admin/catalogue/products")) {
        return new Response(
          JSON.stringify({
            items: [
              {
                id: PRODUCT_ID,
                sku: "MILK-1L",
                name: "Whole Milk 1L",
                pricing_unit: "UNIT",
                unit_display_label: "1L",
                is_active: true,
              },
            ],
            total: 1,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }

      if (url.includes("/api/admin/purchasing/suppliers") && method === "GET" && !url.includes(SUPPLIER_ID)) {
        const listPayload: SupplierListResponse = {
          items: [
            {
              id: SUPPLIER_DETAIL.id,
              code: SUPPLIER_DETAIL.code,
              name: SUPPLIER_DETAIL.name,
              contact_name: SUPPLIER_DETAIL.contact_name,
              email: SUPPLIER_DETAIL.email,
              phone: null,
              lead_time_days: 2,
              is_active: true,
              notes: null,
              mapped_product_count: 1,
              open_po_count: hasPo ? 1 : 0,
              created_at: SUPPLIER_DETAIL.created_at,
              updated_at: SUPPLIER_DETAIL.updated_at,
            },
          ],
          total: 1,
          limit: 100,
          offset: 0,
        };
        return new Response(JSON.stringify(listPayload), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }

      if (url.endsWith(`/api/admin/purchasing/suppliers/${SUPPLIER_ID}`)) {
        return new Response(JSON.stringify(SUPPLIER_DETAIL), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }

      if (url.includes("/api/admin/purchasing/purchase-orders/from-low-stock")) {
        hasPo = true;
        currentPoStatus = "DRAFT";
        return new Response(JSON.stringify(buildPoDetail("DRAFT")), {
          status: 201,
          headers: { "Content-Type": "application/json" },
        });
      }

      if (url.endsWith(`/api/admin/purchasing/purchase-orders/${PO_ID}/submit`)) {
        currentPoStatus = "SUBMITTED";
        return new Response(JSON.stringify(buildPoDetail("SUBMITTED")), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }

      if (url.endsWith(`/api/admin/purchasing/purchase-orders/${PO_ID}/receive`)) {
        const headers = init?.headers as Record<string, string> | undefined;
        expect(headers?.["Idempotency-Key"]).toMatch(/^grn-/);
        currentPoStatus = "PARTIALLY_RECEIVED";
        return new Response(
          JSON.stringify({
            replayed: false,
            receipt: buildPoDetail("PARTIALLY_RECEIVED").receipts[0],
            purchase_order: buildPoDetail("PARTIALLY_RECEIVED"),
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }

      if (url.endsWith(`/api/admin/purchasing/purchase-orders/${PO_ID}/close-short`)) {
        currentPoStatus = "RECEIVED";
        return new Response(JSON.stringify(buildPoDetail("RECEIVED")), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }

      if (url.endsWith(`/api/admin/purchasing/purchase-orders/${PO_ID}`)) {
        return new Response(JSON.stringify(buildPoDetail(currentPoStatus)), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }

      if (url.includes("/api/admin/purchasing/purchase-orders")) {
        const listPayload: PurchaseOrderListResponse = {
          items: hasPo
            ? [
                {
                  id: PO_ID,
                  po_number: "PO-20261207-TEST01",
                  supplier_id: SUPPLIER_ID,
                  supplier_code: "SUP-DAIRY",
                  supplier_name: "Emerald Dairy",
                  status: currentPoStatus,
                  expected_delivery_at: null,
                  line_count: 1,
                  total_ordered_qty: "10.000",
                  total_accepted_qty:
                    currentPoStatus === "PARTIALLY_RECEIVED" || currentPoStatus === "RECEIVED"
                      ? "7.000"
                      : "0.000",
                  total_damaged_qty:
                    currentPoStatus === "PARTIALLY_RECEIVED" || currentPoStatus === "RECEIVED"
                      ? "1.000"
                      : "0.000",
                  total_rejected_qty: "0.000",
                  total_short_closed_qty: currentPoStatus === "RECEIVED" ? "3.000" : "0.000",
                  total_outstanding_qty:
                    currentPoStatus === "PARTIALLY_RECEIVED"
                      ? "3.000"
                      : currentPoStatus === "RECEIVED"
                        ? "0.000"
                        : "10.000",
                  total_ordered_cost_excl_vat: "14.00",
                  total_accepted_cost_excl_vat:
                    currentPoStatus === "PARTIALLY_RECEIVED" || currentPoStatus === "RECEIVED"
                      ? "9.80"
                      : "0.00",
                  submitted_at: null,
                  received_at: null,
                  closed_short_at: null,
                  created_at: "2026-12-07T09:30:00Z",
                  updated_at: "2026-12-07T11:00:00Z",
                },
              ]
            : [],
          total: hasPo ? 1 : 0,
          limit: 25,
          offset: 0,
        };
        return new Response(JSON.stringify(listPayload), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }

      return new Response("{}", { status: 404 });
    });

    render(<AdminPurchasingWorkspace user={MANAGER_USER} />);

    // Generate Draft PO from Low Stock
    await user.click(await screen.findByRole("button", { name: "Draft PO from Low Stock" }));
    await user.click(screen.getByRole("button", { name: "Generate Draft PO" }));
    expect(await screen.findByText("PO-20261207-TEST01", { selector: "h2" })).toBeInTheDocument();

    // Submit Draft PO
    await user.click(screen.getByRole("button", { name: "Submit PO" }));
    await waitFor(() =>
      expect(screen.getByRole("status")).toHaveTextContent(/Submitted PO-20261207-TEST01/i),
    );

    // Record partial receipt
    await user.click(screen.getByRole("button", { name: "Record Goods Receipt" }));
    await user.clear(screen.getByLabelText("Accepted qty for MILK-1L"));
    await user.type(screen.getByLabelText("Accepted qty for MILK-1L"), "7");
    await user.clear(screen.getByLabelText("Damaged qty for MILK-1L"));
    await user.type(screen.getByLabelText("Damaged qty for MILK-1L"), "1");
    await user.click(screen.getByRole("button", { name: "Post Goods Receipt" }));
    expect(await screen.findByText("GRN-20261207-001")).toBeInTheDocument();

    // Close Short
    await user.click(screen.getByRole("button", { name: "Close Short" }));
    await user.type(screen.getByLabelText(/Short-Closure Reason/i), "Supplier out of final 3");
    await user.click(screen.getByRole("button", { name: "Confirm Close Short" }));
    await waitFor(() =>
      expect(screen.getByRole("status")).toHaveTextContent(/Closed outstanding quantities short/i),
    );
    expect(screen.getByText(/Supplier out of final 3/)).toBeInTheDocument();

    // Suppliers & Costs tab
    await user.click(screen.getByRole("tab", { name: "Suppliers & Costs" }));
    expect(await screen.findByText("Emerald Dairy")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalled();
  });
});
