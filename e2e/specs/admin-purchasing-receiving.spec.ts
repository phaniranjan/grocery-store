import { expect, test } from "../fixtures/auth.fixture";
import {
  adminApiRequest,
  loginAdminPortalViaUi,
  loginStoreManagerToken,
  SEED_ADMIN_CREDENTIALS,
  SEED_MANAGER_CREDENTIALS,
  SEED_PICKER_CREDENTIALS,
} from "../fixtures/ops.fixture";

test.describe("3G.5: Suppliers, Purchase Orders & Goods Receiving", () => {
  test("enforces STORE_MANAGER+ RBAC and completes supplier mapping, low-stock draft PO, partial receiving, and short closure", async ({
    page,
    request,
  }) => {
    const suffix = `${Date.now().toString().slice(-6)}`;
    const lowSku = `E2E-PO-MILK-${suffix}`;
    const lowName = `E2E Farm Butter ${suffix}`;
    const supplierCode = `SUP-${suffix}`;
    const supplierName = `E2E Dairy Supplier ${suffix}`;

    const mgrToken = await loginStoreManagerToken(request);

    const catResp = await adminApiRequest(request, "GET", "/api/v1/admin/categories", mgrToken);
    expect(catResp.status()).toBe(200);
    const categories = (await catResp.json()) as Array<{ id: string }>;
    const categoryId = categories[0]?.id;
    expect(categoryId).toBeTruthy();

    const vatResp = await adminApiRequest(request, "GET", "/api/v1/admin/tax-categories", mgrToken);
    expect(vatResp.status()).toBe(200);
    const vatCategories = (await vatResp.json()) as Array<{ id: string; code: string }>;
    const zeroVat = vatCategories.find((t) => t.code === "ZERO_0") ?? vatCategories[0];
    expect(zeroVat).toBeTruthy();

    const createProdResp = await adminApiRequest(request, "POST", "/api/v1/admin/products", mgrToken, {
      category_id: categoryId,
      tax_category_id: zeroVat!.id,
      sku: lowSku,
      name: lowName,
      pricing_unit: "UNIT",
      unit_display_label: "454g",
      unit_price_incl_vat: "4.10",
      initial_stock_qty: "0",
      low_stock_threshold: "10",
    });
    expect(createProdResp.status(), await createProdResp.text()).toBe(201);
    const lowProductId = ((await createProdResp.json()) as { id: string }).id;

    try {
      // 1. PICKER_STAFF cannot view Purchasing nav link, access /admin/purchasing, or hit BFF APIs
      await page.goto("/admin/login");
      await loginAdminPortalViaUi(page, SEED_PICKER_CREDENTIALS);
      await expect(page).toHaveURL(/\/admin$/);

      const pickerNav = page.getByRole("navigation", { name: /operations navigation/i });
      await expect(pickerNav.getByRole("link", { name: /^purchasing$/i })).toHaveCount(0);

      await page.goto("/admin/purchasing");
      await expect(page.getByRole("heading", { name: /access denied/i })).toBeVisible();
      await expect(page.getByRole("main")).toContainText(/Store Manager/i);

      const pickerBffStatuses = await page.evaluate(async () => {
        const [supResp, poResp] = await Promise.all([
          fetch("/api/admin/purchasing/suppliers"),
          fetch("/api/admin/purchasing/purchase-orders"),
        ]);
        return { sup: supResp.status, po: poResp.status };
      });
      expect(pickerBffStatuses).toEqual({ sup: 403, po: 403 });

      await page.getByRole("banner").getByRole("button", { name: /sign out/i }).click();
      await expect(page).toHaveURL(/\/admin\/login\?reason=signed_out$/);

      // 2. STORE_MANAGER creates supplier, maps low-stock SKU at €1.80, and drafts PO from low stock
      await loginAdminPortalViaUi(page, SEED_MANAGER_CREDENTIALS);
      await expect(page).toHaveURL(/\/admin$/);

      const managerNav = page.getByRole("navigation", { name: /operations navigation/i });
      await managerNav.getByRole("link", { name: /^purchasing$/i }).click();
      await expect(page).toHaveURL(/\/admin\/purchasing$/);
      await expect(page.getByRole("heading", { name: /purchasing & receiving/i })).toBeVisible();

      await page.getByRole("tab", { name: "Suppliers & Costs" }).click();
      await page.getByRole("button", { name: "New Supplier" }).click();
      await page.getByLabel(/Supplier Code/i).fill(supplierCode);
      await page.getByLabel(/Supplier Name/i).fill(supplierName);
      await page.getByRole("button", { name: "Create Supplier" }).click();
      await expect(page.getByRole("status")).toContainText(supplierCode);

      await page.getByLabel("Catalogue Product").selectOption(lowProductId);
      await page.getByLabel(/Cost € Excl\. VAT/i).fill("1.80");
      await page.getByLabel("Supplier SKU").fill(`SUP-SKU-${suffix}`);
      await page.getByRole("button", { name: "Save Product Cost" }).click();
      await expect(page.getByRole("status")).toContainText(supplierName);

      // Draft PO from low stock (shortfall = 10 - 0 = 10) -> stays DRAFT
      await page.getByRole("button", { name: "Draft Low-Stock PO" }).click();
      const poHeading = page.locator("h2", { hasText: /^PO-/ });
      await expect(poHeading).toBeVisible();
      const poNumber = (await poHeading.textContent())?.trim() ?? "";
      expect(poNumber).toMatch(/^PO-/);
      await expect(page.getByLabel(`Draft ordered qty for ${lowSku}`)).toHaveValue("10.000");

      // Submit PO manually
      await page.getByRole("button", { name: "Submit PO" }).click();
      await expect(page.getByRole("status")).toContainText(`Submitted ${poNumber}`);

      // Partial delivery: 7 accepted, 1 damaged, 1 rejected -> 3 outstanding (PARTIALLY_RECEIVED)
      await page.getByRole("button", { name: "Record Goods Receipt" }).click();
      await page.getByLabel(`Accepted qty for ${lowSku}`).fill("7");
      await page.getByLabel(`Damaged qty for ${lowSku}`).fill("1");
      await page.getByLabel(`Rejected qty for ${lowSku}`).fill("1");
      await page.getByLabel(/Delivery Note/i).fill("Van drop #1");
      await page.getByRole("button", { name: "Post Goods Receipt" }).click();

      await expect(page.getByRole("status")).toContainText("Partially Received");
      await expect(page.getByText(/^GRN-/)).toBeVisible();

      // Verify Inventory received ONLY +7 (damaged & rejected excluded) with RESTOCK movement
      await page.goto("/admin/inventory");
      await page.getByPlaceholder(/search by sku/i).fill(lowSku);
      await page.getByRole("button", { name: /^search$/i }).click();
      const invRow = page.locator("tr", { hasText: lowSku });
      await expect(invRow).toBeVisible();
      await expect(invRow).toContainText("7.000");

      await invRow.getByRole("button", { name: /^history$/i }).click();
      const historyDialog = page.getByRole("dialog", { name: /stock movement ledger/i });
      await expect(historyDialog.getByText("+7.000")).toBeVisible();
      await expect(historyDialog.getByText(new RegExp(poNumber))).toBeVisible();
      await historyDialog.getByRole("button", { name: /done/i }).click();

      // Return to /admin/purchasing and explicitly close short the remaining 3 units -> RECEIVED
      await page.goto("/admin/purchasing");
      await page.getByRole("button", { name: new RegExp(poNumber) }).click();
      await page.getByRole("button", { name: "Close Short" }).click();
      await page.getByLabel(/Short-Closure Reason/i).fill("Final 3 packs unavailable from farm");
      await page.getByRole("button", { name: "Confirm Close Short" }).click();

      await expect(page.getByRole("status")).toContainText(/Closed outstanding quantities short/i);
      await expect(page.getByText(/Final 3 packs unavailable from farm/)).toBeVisible();

      // Confirm Inventory stays at 7.000 (short closure creates zero stock changes)
      await page.goto("/admin/inventory");
      await page.getByPlaceholder(/search by sku/i).fill(lowSku);
      await page.getByRole("button", { name: /^search$/i }).click();
      await expect(page.locator("tr", { hasText: lowSku })).toContainText("7.000");

      // 3. ADMIN can also access /admin/purchasing cleanly
      await page.getByRole("banner").getByRole("button", { name: /sign out/i }).click();
      await expect(page).toHaveURL(/\/admin\/login\?reason=signed_out$/);

      await loginAdminPortalViaUi(page, SEED_ADMIN_CREDENTIALS);
      await expect(page).toHaveURL(/\/admin$/);
      await page.goto("/admin/purchasing");
      await expect(page.getByRole("heading", { name: /purchasing & receiving/i })).toBeVisible();
    } finally {
      try {
        await adminApiRequest(request, "PATCH", `/api/v1/admin/products/${lowProductId}`, mgrToken, {
          is_active: false,
        });
      } catch {
        // Ignore cleanup failures
      }
    }
  });
});
