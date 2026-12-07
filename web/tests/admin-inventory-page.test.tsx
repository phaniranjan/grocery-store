import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import AdminInventoryPage from "@/app/(admin)/admin/inventory/page";
import { AdminInventoryWorkspace } from "@/components/admin/inventory/admin-inventory-workspace";
import type { AuthenticatedUser, UserRole } from "@/lib/auth/roles";
import type { InventoryItem } from "@/lib/inventory/types";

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
  usePathname: () => "/admin/inventory",
  useRouter: () => mockRouter,
}));

vi.mock("@/lib/auth/server-session", () => ({
  getAdminSessionUser: (options?: { allowedRoles?: ReadonlySet<UserRole> }) =>
    getAdminSessionUserMock(options),
}));

const ADMIN_USER: AuthenticatedUser = {
  id: "44444444-4444-4444-4444-444444444444",
  email: "manager@grocerystore.ie",
  role: "STORE_MANAGER",
  is_active: true,
  email_verified_at: null,
  created_at: "2026-12-03T10:00:00Z",
};

const MILK_ITEM: InventoryItem = {
  product_id: "11111111-1111-1111-1111-111111111111",
  sku: "MILK-1L",
  barcode: "539000100001",
  product_name: "Whole Milk 1L",
  pricing_unit: "UNIT",
  unit_display_label: "1L",
  is_active: true,
  on_hand_qty: "4.000",
  reserved_qty: "1.000",
  available_qty: "3.000",
  low_stock_threshold: "5.000",
  in_stock: true,
  low_stock: true,
  version: 1,
  updated_at: "2026-12-03T12:00:00Z",
};

const APPLES_ITEM: InventoryItem = {
  product_id: "22222222-2222-2222-2222-222222222222",
  sku: "APPLES-KG",
  barcode: null,
  product_name: "Irish Apples",
  pricing_unit: "KG",
  unit_display_label: "1kg",
  is_active: true,
  on_hand_qty: "12.500",
  reserved_qty: "0.000",
  available_qty: "12.500",
  low_stock_threshold: "2.000",
  in_stock: true,
  low_stock: false,
  version: 2,
  updated_at: "2026-12-03T12:00:00Z",
};

describe("AdminInventoryPage and Workspace", () => {
  beforeEach(() => {
    redirectMock.mockClear();
    replaceMock.mockReset();
    getAdminSessionUserMock.mockReset();
    vi.restoreAllMocks();
  });

  it("redirects unauthenticated visitors with next param, blocks CUSTOMER, and allows PICKER_STAFF read-only", async () => {
    getAdminSessionUserMock.mockResolvedValueOnce({ status: "unauthenticated" });
    await expect(AdminInventoryPage()).rejects.toThrow(
      "NEXT_REDIRECT:/admin/login?next=%2Fadmin%2Finventory",
    );

    getAdminSessionUserMock.mockResolvedValueOnce({
      status: "forbidden",
      reason: "not_staff",
      user: { ...ADMIN_USER, role: "CUSTOMER" },
    });
    const deniedUi = await AdminInventoryPage();
    const { unmount } = render(deniedUi);
    expect(screen.getByRole("heading", { name: /access denied/i })).toBeInTheDocument();
    unmount();

    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          items: [MILK_ITEM],
          total: 1,
          limit: 20,
          offset: 0,
        }),
        { status: 200 },
      ),
    );

    const pickerUser: AuthenticatedUser = {
      ...ADMIN_USER,
      email: "picker@grocerystore.ie",
      role: "PICKER_STAFF",
    };
    getAdminSessionUserMock.mockResolvedValueOnce({
      status: "authenticated",
      user: pickerUser,
    });
    const pickerUi = await AdminInventoryPage();
    render(pickerUi);

    expect(getAdminSessionUserMock.mock.calls[2]?.[0]?.allowedRoles?.has("PICKER_STAFF")).toBe(true);
    expect(await screen.findByText("Whole Milk 1L")).toBeInTheDocument();
    expect(screen.getByText(/read-only view/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^adjust$/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^history$/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /bulk csv stock-take/i })).not.toBeInTheDocument();
  });

  it("lists stock balances, filters low stock, adjusts stock, views movements, and imports CSV", async () => {
    const user = userEvent.setup();
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      // 1. Initial load
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            items: [MILK_ITEM, APPLES_ITEM],
            total: 2,
            limit: 20,
            offset: 0,
          }),
          { status: 200 },
        ),
      )
      // 2. Low-stock filter toggle
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            items: [MILK_ITEM],
            total: 1,
            limit: 20,
            offset: 0,
          }),
          { status: 200 },
        ),
      )
      // 3. Adjust POST
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            item: {
              ...MILK_ITEM,
              on_hand_qty: "14.000",
              available_qty: "13.000",
              low_stock: false,
              version: 2,
            },
            movement: {
              id: "99999999-9999-9999-9999-999999999999",
              product_id: MILK_ITEM.product_id,
              delta_qty: "10.000",
              reason: "RESTOCK",
              reference_id: null,
              note: "Morning crate",
              actor_user_id: ADMIN_USER.id,
              created_at: "2026-12-03T12:05:00Z",
            },
          }),
          { status: 200 },
        ),
      )
      // 4. Reload after adjust
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            items: [
              {
                ...MILK_ITEM,
                on_hand_qty: "14.000",
                available_qty: "13.000",
                low_stock: false,
                version: 2,
              },
            ],
            total: 1,
            limit: 20,
            offset: 0,
          }),
          { status: 200 },
        ),
      )
      // 5. History GET
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            items: [
              {
                id: "99999999-9999-9999-9999-999999999999",
                product_id: MILK_ITEM.product_id,
                delta_qty: "10.000",
                reason: "RESTOCK",
                reference_id: null,
                note: "Morning crate",
                actor_user_id: ADMIN_USER.id,
                created_at: "2026-12-03T12:05:00Z",
              },
            ],
            total: 1,
            limit: 10,
            offset: 0,
          }),
          { status: 200 },
        ),
      )
      // 6. Bulk CSV POST
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            batch_id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
            processed_count: 1,
            adjusted_count: 1,
            skipped_count: 0,
            items: [],
          }),
          { status: 200 },
        ),
      )
      // 7. Reload after bulk CSV
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            items: [MILK_ITEM],
            total: 1,
            limit: 20,
            offset: 0,
          }),
          { status: 200 },
        ),
      );

    render(<AdminInventoryWorkspace user={ADMIN_USER} />);

    expect(await screen.findByText("Whole Milk 1L")).toBeInTheDocument();
    expect(screen.getByText("Irish Apples")).toBeInTheDocument();
    expect(screen.getByText("Low Stock")).toBeInTheDocument();

    // Filter low-stock only
    await user.click(screen.getByLabelText(/low stock only/i));
    await waitFor(() => {
      expect(screen.queryByText("Irish Apples")).not.toBeInTheDocument();
    });
    expect(fetchMock.mock.calls[1]?.[0]).toContain("low_stock_only=true");

    // Open Adjust modal for Whole Milk 1L and test client UNIT fractional guard first
    await user.click(screen.getByRole("button", { name: /^adjust$/i }));
    const dialog = screen.getByRole("dialog", { name: /adjust stock & threshold/i });
    const deltaInput = within(dialog).getByLabelText(/quantity change/i);
    await user.type(deltaInput, "1.5");
    await user.click(within(dialog).getByRole("button", { name: /save adjustment/i }));
    expect(within(dialog).getByRole("alert")).toHaveTextContent(
      /UNIT products must be a whole number/i,
    );

    // Submit valid RESTOCK
    await user.clear(deltaInput);
    await user.type(deltaInput, "10");
    await user.type(within(dialog).getByLabelText(/audit note/i), "Morning crate");
    await user.click(within(dialog).getByRole("button", { name: /save adjustment/i }));

    expect(await screen.findByRole("status")).toHaveTextContent(/Updated MILK-1L/i);

    // View movement ledger modal
    await user.click(screen.getByRole("button", { name: /^history$/i }));
    const historyDialog = await screen.findByRole("dialog", { name: /stock movement ledger/i });
    expect(await within(historyDialog).findByText("Morning crate")).toBeInTheDocument();
    expect(within(historyDialog).getByText("+10.000")).toBeInTheDocument();
    await user.click(within(historyDialog).getByRole("button", { name: /done/i }));

    // Bulk CSV import modal
    await user.click(screen.getByRole("button", { name: /bulk csv stock-take/i }));
    const csvDialog = screen.getByRole("dialog", { name: /bulk csv stock-take import/i });
    const fileInput = within(csvDialog).getByLabelText(/csv stock-take file/i);
    const csvFile = new File(["sku,counted_qty\nMILK-1L,18\n"], "stock.csv", { type: "text/csv" });
    await user.upload(fileInput, csvFile);
    await user.click(within(csvDialog).getByRole("button", { name: /import csv/i }));

    expect(await screen.findByRole("status")).toHaveTextContent(
      /Imported stock-take batch aaaaaaaa: 1 SKUs processed, 1 adjusted/i,
    );
  });

  it("displays structured backend errors and redirects when BFF returns 401", async () => {
    const user = userEvent.setup();
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            items: [MILK_ITEM],
            total: 1,
            limit: 20,
            offset: 0,
          }),
          { status: 200 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: {
              code: "UNKNOWN_SKU",
              message: "CSV contains one or more unknown SKUs.",
              details: [{ row: 2, sku: "MISSING-SKU" }],
            },
          }),
          { status: 404 },
        ),
      )
      .mockResolvedValueOnce(new Response(JSON.stringify({ error: { code: "SESSION_EXPIRED" } }), { status: 401 }));

    render(<AdminInventoryWorkspace user={ADMIN_USER} />);
    await screen.findByText("Whole Milk 1L");

    await user.click(screen.getByRole("button", { name: /bulk csv stock-take/i }));
    const csvDialog = screen.getByRole("dialog", { name: /bulk csv stock-take import/i });
    const fileInput = within(csvDialog).getByLabelText(/csv stock-take file/i);
    await user.upload(
      fileInput,
      new File(["sku,counted_qty\nMISSING-SKU,5\n"], "bad.csv", { type: "text/csv" }),
    );
    await user.click(within(csvDialog).getByRole("button", { name: /import csv/i }));

    const alert = await within(csvDialog).findByRole("alert");
    expect(alert).toHaveTextContent(/unknown SKUs/i);
    expect(alert).toHaveTextContent(/Row 2 · SKU MISSING-SKU/i);

    await user.click(within(csvDialog).getByRole("button", { name: /cancel/i }));
    await user.click(screen.getByRole("button", { name: /refresh/i }));
    await waitFor(() => {
      expect(replaceMock).toHaveBeenCalledWith("/admin/login?reason=session_expired");
    });
  });

  it("supports search/clear filters, STOCK_TAKE count with reserved floor guard, version conflict, movement reason filter, and skipped CSV summary", async () => {
    const user = userEvent.setup();
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      // 1. Initial load
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            items: [MILK_ITEM, APPLES_ITEM],
            total: 2,
            limit: 20,
            offset: 0,
          }),
          { status: 200 },
        ),
      )
      // 2. Export Stock-Take CSV returns 422 too large error cleanly in UI alert
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: {
              code: "INVENTORY_EXPORT_TOO_LARGE",
              message: "Apply a search term or stock filter before exporting.",
              details: [{ total: 10001, max_rows: 10000 }],
            },
          }),
          { status: 422, headers: { "Content-Type": "application/json" } },
        ),
      )
      // 3. Search submit
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            items: [MILK_ITEM],
            total: 1,
            limit: 20,
            offset: 0,
          }),
          { status: 200 },
        ),
      )
      // 4. Clear filters reload
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            items: [MILK_ITEM, APPLES_ITEM],
            total: 2,
            limit: 20,
            offset: 0,
          }),
          { status: 200 },
        ),
      )
      // 4. Stale version 409 response on STOCK_TAKE_COUNT
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: {
              code: "INVENTORY_VERSION_CONFLICT",
              message: "Stock record was updated by another user. Refresh and retry.",
              details: [{ sku: "MILK-1L", expected_version: 1, current_version: 2 }],
            },
          }),
          { status: 409 },
        ),
      )
      // 5. History initial load
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            items: [
              {
                id: "99999999-9999-9999-9999-999999999999",
                product_id: MILK_ITEM.product_id,
                delta_qty: "4.000",
                reason: "STOCK_TAKE",
                reference_id: "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
                note: "Batch count",
                actor_user_id: ADMIN_USER.id,
                created_at: "2026-12-03T12:05:00Z",
              },
            ],
            total: 1,
            limit: 10,
            offset: 0,
          }),
          { status: 200 },
        ),
      )
      // 6. History filtered by DAMAGE
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            items: [],
            total: 0,
            limit: 10,
            offset: 0,
          }),
          { status: 200 },
        ),
      )
      // 7. Contradictory RESTOCK error on bulk CSV
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: {
              code: "INVALID_CSV_ADJUSTMENT",
              message: "CSV reason conflicts with stock delta direction.",
              details: [
                {
                  row: 2,
                  sku: "MILK-1L",
                  field: "reason",
                  reason: "RESTOCK",
                  current_on_hand_qty: "4.000",
                  counted_qty: "2.000",
                  delta_qty: "-2.000",
                },
              ],
            },
          }),
          { status: 422 },
        ),
      )
      // 8. Valid bulk CSV with skipped_count = 1
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            batch_id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
            processed_count: 2,
            adjusted_count: 1,
            skipped_count: 1,
            items: [
              {
                ...APPLES_ITEM,
                on_hand_qty: "12.500",
                available_qty: "12.500",
              },
            ],
          }),
          { status: 200 },
        ),
      )
      // 9. Reload after bulk CSV
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            items: [MILK_ITEM, APPLES_ITEM],
            total: 2,
            limit: 20,
            offset: 0,
          }),
          { status: 200 },
        ),
      );

    render(<AdminInventoryWorkspace user={ADMIN_USER} />);
    await screen.findByText("Whole Milk 1L");
    await user.click(screen.getByRole("button", { name: /export stock-take csv/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Apply a search term or stock filter before exporting/i,
    );
    expect(screen.getByRole("alert")).toHaveTextContent(/matching SKUs 10001 \(limit 10000\)/i);

    // Search and clear filters
    await user.type(screen.getByPlaceholderText(/search by sku/i), "MILK");
    await user.click(screen.getByRole("button", { name: /^search$/i }));
    await waitFor(() => {
      expect(fetchMock.mock.calls[2]?.[0]).toContain("q=MILK");
    });
    await user.click(screen.getByRole("button", { name: /clear filters/i }));
    await screen.findByText("Irish Apples");

    // Adjust modal: STOCK_TAKE_COUNT reserved floor validation + 409 version conflict
    const adjustButtons = screen.getAllByRole("button", { name: /^adjust$/i });
    await user.click(adjustButtons[0]!);
    const dialog = screen.getByRole("dialog", { name: /adjust stock & threshold/i });
    await user.selectOptions(within(dialog).getByLabelText(/operation mode/i), "STOCK_TAKE_COUNT");
    const countedInput = within(dialog).getByLabelText(/counted on-hand stock/i);
    await user.clear(countedInput);
    await user.type(countedInput, "0");
    await user.click(within(dialog).getByRole("button", { name: /save adjustment/i }));
    expect(within(dialog).getByRole("alert")).toHaveTextContent(
      /cannot be below reserved quantity \(1\.000\)/i,
    );

    await user.clear(countedInput);
    await user.type(countedInput, "10");
    await user.click(within(dialog).getByRole("button", { name: /save adjustment/i }));
    const conflictAlert = await within(dialog).findByRole("alert");
    expect(conflictAlert).toHaveTextContent(/version 1 vs 2/i);
    const adjustBody = JSON.parse(String(fetchMock.mock.calls[4]?.[1]?.body));
    expect(adjustBody.expected_version).toBe(1);
    await user.click(within(dialog).getByRole("button", { name: /cancel/i }));

    // Movement history reason filter & reference display
    const historyButtons = screen.getAllByRole("button", { name: /^history$/i });
    await user.click(historyButtons[0]!);
    const historyDialog = await screen.findByRole("dialog", { name: /stock movement ledger/i });
    expect(await within(historyDialog).findByText("#bbbbbbbb")).toBeInTheDocument();
    await user.selectOptions(within(historyDialog).getByLabelText(/filter by reason/i), "DAMAGE");
    expect(await within(historyDialog).findByText(/no inventory movements recorded/i)).toBeInTheDocument();
    await user.click(within(historyDialog).getByRole("button", { name: /done/i }));

    // Bulk CSV: empty file client guard, contradictory RESTOCK error details, and valid batch summary
    await user.click(screen.getByRole("button", { name: /bulk csv stock-take/i }));
    const csvDialog = screen.getByRole("dialog", { name: /bulk csv stock-take import/i });
    const fileInput = within(csvDialog).getByLabelText(/csv stock-take file/i);
    await user.upload(fileInput, new File([""], "empty.csv", { type: "text/csv" }));
    await user.click(within(csvDialog).getByRole("button", { name: /import csv/i }));
    expect(within(csvDialog).getByRole("alert")).toHaveTextContent(/empty/i);

    await user.upload(
      fileInput,
      new File(["sku,counted_qty,reason\nMILK-1L,2,RESTOCK\n"], "bad.csv", { type: "text/csv" }),
    );
    await user.click(within(csvDialog).getByRole("button", { name: /import csv/i }));
    const csvAlert = await within(csvDialog).findByRole("alert");
    expect(csvAlert).toHaveTextContent(/Row 2 · SKU MILK-1L .* reason RESTOCK/i);

    await user.upload(
      fileInput,
      new File(["sku,counted_qty\nAPPLES-KG,12.500\nMILK-1L,4\n"], "ok.csv", { type: "text/csv" }),
    );
    await user.click(within(csvDialog).getByRole("button", { name: /import csv/i }));

    expect(await screen.findByRole("status")).toHaveTextContent(
      /2 SKUs processed, 1 adjusted, 1 skipped/i,
    );
    expect(await screen.findByText(/Last Batch #cccccccc · 1 adjusted · 1 skipped/i)).toBeInTheDocument();
  });
});
