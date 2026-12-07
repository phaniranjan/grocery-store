import { expect, test } from "../fixtures/auth.fixture";
import { prepareCollectionCheckout } from "../fixtures/checkout.fixture";
import {
  adminApiRequest,
  loginAdminPortalViaUi,
  loginStoreManagerToken,
  SEED_ADMIN_CREDENTIALS,
  SEED_MANAGER_CREDENTIALS,
  SEED_PICKER_CREDENTIALS,
} from "../fixtures/ops.fixture";
import { SEED_PRODUCTS } from "../fixtures/test-data";

test.describe("3G.4: Admin operational reporting & visibility", () => {
  test("enforces STORE_MANAGER+ RBAC and verifies low-stock, daily sales, Irish VAT/DRS, and reconciliation reports", async ({
    page,
    request,
    authenticatedCustomer,
  }) => {
    expect(authenticatedCustomer.email).toBeTruthy();

    const suffix = `${Date.now().toString().slice(-6)}`;
    const outSku = `E2E-RPT-OUT-${suffix}`;
    const lowSku = `E2E-RPT-LOW-${suffix}`;
    const outName = `E2E Empty Butter ${suffix}`;
    const lowName = `E2E Low Cheddar ${suffix}`;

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

    const outCreate = await adminApiRequest(request, "POST", "/api/v1/admin/products", mgrToken, {
      category_id: categoryId,
      tax_category_id: zeroVat!.id,
      sku: outSku,
      name: outName,
      pricing_unit: "UNIT",
      unit_display_label: "454g",
      unit_price_incl_vat: "3.95",
      initial_stock_qty: "0",
      low_stock_threshold: "6",
    });
    expect(outCreate.status(), await outCreate.text()).toBe(201);
    const outProductId = ((await outCreate.json()) as { id: string }).id;

    const lowCreate = await adminApiRequest(request, "POST", "/api/v1/admin/products", mgrToken, {
      category_id: categoryId,
      tax_category_id: zeroVat!.id,
      sku: lowSku,
      name: lowName,
      pricing_unit: "UNIT",
      unit_display_label: "200g",
      unit_price_incl_vat: "2.80",
      initial_stock_qty: "2",
      low_stock_threshold: "5",
    });
    expect(lowCreate.status(), await lowCreate.text()).toBe(201);
    const lowProductId = ((await lowCreate.json()) as { id: string }).id;

    try {
      // 1. Place and settle a real customer order containing Standard 23% VAT + DRS deposit
      await prepareCollectionCheckout(page, {
        productName: SEED_PRODUCTS.gingerBeer.name,
        quantity: 2,
      });
      await page.getByRole("button", { name: "Place Order & Pay" }).click();
      await page.getByRole("button", { name: "Complete Simulated Payment" }).click();
      await expect(page.getByRole("heading", { name: "Order Confirmed" })).toBeVisible();

      // 2. Verify PICKER_STAFF cannot view Reports link, page, or BFF endpoints
      await page.goto("/admin/login");
      await loginAdminPortalViaUi(page, SEED_PICKER_CREDENTIALS);
      await expect(page).toHaveURL(/\/admin$/);

      const pickerNav = page.getByRole("navigation", { name: /operations navigation/i });
      await expect(pickerNav.getByRole("link", { name: /^reports$/i })).toHaveCount(0);

      await page.goto("/admin/reports");
      await expect(page.getByRole("heading", { name: /access denied/i })).toBeVisible();
      await expect(page.getByRole("main")).toContainText(/Store Manager/i);

      const pickerStatuses = await page.evaluate(async () => {
        const endpoints = [
          "/api/admin/reports/low-stock",
          "/api/admin/reports/daily-sales",
          "/api/admin/reports/vat-summary",
          "/api/admin/reports/reconciliation",
        ];
        const results = await Promise.all(endpoints.map((ep) => fetch(ep)));
        return results.map((r) => r.status);
      });
      expect(pickerStatuses).toEqual([403, 403, 403, 403]);

      await page.getByRole("banner").getByRole("button", { name: /sign out/i }).click();
      await expect(page).toHaveURL(/\/admin\/login\?reason=signed_out$/);

      // 3. Log in as STORE_MANAGER and navigate to /admin/reports
      await loginAdminPortalViaUi(page, SEED_MANAGER_CREDENTIALS);
      await expect(page).toHaveURL(/\/admin$/);

      const managerNav = page.getByRole("navigation", { name: /operations navigation/i });
      await managerNav.getByRole("link", { name: /^reports$/i }).click();
      await expect(page).toHaveURL(/\/admin\/reports$/);
      await expect(page.getByRole("heading", { name: /operational reports/i })).toBeVisible();

      // 4. Low Stock tab: severity order, filters, Restock link, CSV download & content
      await page.locator("#low-stock-search").fill(suffix);
      await page.getByRole("button", { name: /^search$/i }).click();

      const outRow = page.locator("tr", { hasText: outSku });
      const lowRow = page.locator("tr", { hasText: lowSku });
      await expect(outRow).toBeVisible();
      await expect(lowRow).toBeVisible();
      await expect(outRow).toContainText("Out of stock");
      await expect(outRow).toContainText("6.000");
      await expect(lowRow).toContainText("Low stock");
      await expect(lowRow).toContainText("3.000");
      await expect(outRow.getByRole("link", { name: /restock in inventory/i })).toHaveAttribute(
        "href",
        "/admin/inventory",
      );

      await page.getByLabel(/out of stock only/i).check();
      await expect(outRow).toBeVisible();
      await expect(lowRow).toHaveCount(0);

      await page.getByLabel(/out of stock only/i).uncheck();
      await expect(lowRow).toBeVisible();

      const [lowStockCsvDownload] = await Promise.all([
        page.waitForEvent("download"),
        page.getByRole("button", { name: /export low-stock csv/i }).click(),
      ]);
      expect(lowStockCsvDownload.suggestedFilename()).toBe("low-stock-report.csv");

      const lowCsvResp = await page.request.get(
        `/api/admin/reports/low-stock?format=csv&q=${encodeURIComponent(suffix)}`,
      );
      expect(lowCsvResp.status()).toBe(200);
      expect(lowCsvResp.headers()["content-type"]).toContain("text/csv");
      const lowCsvText = await lowCsvResp.text();
      expect(lowCsvText).toContain("sku,product_name");
      expect(lowCsvText).toContain(outSku);
      expect(lowCsvText).toContain(lowSku);

      // 5. Daily Sales tab: settled order reflected in UTC summary
      await page.getByRole("tab", { name: "Daily Sales" }).click();
      await expect(page.getByText("Net Revenue")).toBeVisible();
      const todayUtc = new Date().toISOString().slice(0, 10);
      const todayRow = page.locator("tr", { hasText: todayUtc });
      await expect(todayRow).toBeVisible();
      await expect(todayRow).not.toContainText("No daily sales activity recorded");

      await page.getByRole("button", { name: /apply range/i }).click();
      await expect(todayRow).toBeVisible();

      // 6. Irish VAT & DRS tab: Standard 23% + DRS Deposit buckets & CSV export
      await page.getByRole("tab", { name: "Irish VAT & DRS" }).click();
      await expect(page.getByText("Merchandise — Standard 23%")).toBeVisible();
      await expect(page.getByText("Irish DRS Deposit (0% VAT)")).toBeVisible();

      const [vatCsvDownload] = await Promise.all([
        page.waitForEvent("download"),
        page.getByRole("button", { name: /export vat summary csv/i }).click(),
      ]);
      expect(vatCsvDownload.suggestedFilename()).toMatch(/^irish-vat-summary-.*\.csv$/);

      const vatCsvResp = await page.request.get(
        `/api/admin/reports/vat-summary?format=csv&from=${todayUtc}&to=${todayUtc}`,
      );
      expect(vatCsvResp.status()).toBe(200);
      const vatCsvText = await vatCsvResp.text();
      expect(vatCsvText).toContain("STANDARD_23");
      expect(vatCsvText).toContain("DRS_DEPOSIT");

      // 7. Reconciliation tab
      await page.getByRole("tab", { name: "Reconciliation" }).click();
      const reconSelect = page.getByLabel(/filter by reconciliation status/i);
      await expect(reconSelect).toBeVisible();
      await reconSelect.selectOption("MATCHED");
      await reconSelect.selectOption("");

      // 8. ADMIN also accesses /admin/reports cleanly
      await page.getByRole("banner").getByRole("button", { name: /sign out/i }).click();
      await expect(page).toHaveURL(/\/admin\/login\?reason=signed_out$/);

      await loginAdminPortalViaUi(page, SEED_ADMIN_CREDENTIALS);
      await expect(page).toHaveURL(/\/admin$/);
      await page.goto("/admin/reports");
      await expect(page.getByRole("heading", { name: /operational reports/i })).toBeVisible();
    } finally {
      try {
        for (const productId of [outProductId, lowProductId]) {
          await adminApiRequest(
            request,
            "POST",
            `/api/v1/admin/inventory/${productId}/adjust`,
            mgrToken,
            {
              delta_qty: "10",
              reason: "RESTOCK",
              note: "E2E cleanup",
            },
          );
          await adminApiRequest(
            request,
            "PATCH",
            `/api/v1/admin/products/${productId}`,
            mgrToken,
            {
              is_active: false,
            },
          );
        }
      } catch {
        // Ignore cleanup failures if test aborted before creating SKUs.
      }
    }
  });
});
