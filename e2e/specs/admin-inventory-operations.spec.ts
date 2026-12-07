import { expect, test } from "../fixtures/auth.fixture";
import { inspectInventoryDbState, setInventoryDbState } from "../fixtures/db.fixture";
import {
  adminApiRequest,
  loginAdminPortalViaUi,
  loginStoreManagerToken,
  SEED_ADMIN_CREDENTIALS,
  SEED_MANAGER_CREDENTIALS,
  SEED_PICKER_CREDENTIALS,
} from "../fixtures/ops.fixture";

test.describe("Admin inventory management and stock operations", () => {
  test("supports search/filters, manual adjustments, version/reserved guards, movement history, CSV export, and atomic bulk import", async ({
    page,
    request,
  }) => {
    const suffix = `${Date.now().toString().slice(-6)}`;
    const unitSku = `E2E-INV-U-${suffix}`;
    const kgSku = `E2E-INV-K-${suffix}`;
    const zeroSku = `E2E-INV-Z-${suffix}`;

    const unitName = `E2E Oat Milk ${suffix}`;
    const kgName = `E2E Deli Cheese ${suffix}`;
    const zeroName = `E2E SoldOut Honey ${suffix}`;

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

    const unitCreate = await adminApiRequest(request, "POST", "/api/v1/admin/products", mgrToken, {
      category_id: categoryId,
      tax_category_id: zeroVat!.id,
      sku: unitSku,
      name: unitName,
      pricing_unit: "UNIT",
      unit_display_label: "1L",
      unit_price_incl_vat: "2.40",
      initial_stock_qty: "20",
      low_stock_threshold: "5",
    });
    expect(unitCreate.status(), await unitCreate.text()).toBe(201);
    const unitProductId = ((await unitCreate.json()) as { id: string }).id;

    const kgCreate = await adminApiRequest(request, "POST", "/api/v1/admin/products", mgrToken, {
      category_id: categoryId,
      tax_category_id: zeroVat!.id,
      sku: kgSku,
      name: kgName,
      pricing_unit: "KG",
      unit_display_label: "1 kg",
      estimated_weight_grams: 1000,
      unit_price_incl_vat: "11.50",
      initial_stock_qty: "8.500",
      low_stock_threshold: "3.000",
    });
    expect(kgCreate.status(), await kgCreate.text()).toBe(201);

    const zeroCreate = await adminApiRequest(request, "POST", "/api/v1/admin/products", mgrToken, {
      category_id: categoryId,
      tax_category_id: zeroVat!.id,
      sku: zeroSku,
      name: zeroName,
      pricing_unit: "UNIT",
      unit_display_label: "340g",
      unit_price_incl_vat: "4.80",
      initial_stock_qty: "0",
      low_stock_threshold: "2",
    });
    expect(zeroCreate.status(), await zeroCreate.text()).toBe(201);

    try {
      // 1. PICKER_STAFF read-only search/filter + blocked export BFF endpoint
      await page.goto("/admin/login");
      await loginAdminPortalViaUi(page, SEED_PICKER_CREDENTIALS);
      await expect(page).toHaveURL(/\/admin$/);

      await page.goto("/admin/inventory");
      await expect(
        page.getByRole("heading", { name: /inventory availability \(read-only\)/i }),
      ).toBeVisible();
      await expect(page.getByRole("button", { name: /export stock-take csv/i })).toHaveCount(0);
      await expect(page.getByRole("button", { name: /bulk csv stock-take/i })).toHaveCount(0);

      await page.getByPlaceholder(/search by sku/i).fill(zeroSku);
      await page.getByRole("button", { name: /^search$/i }).click();
      await expect(page.locator("tr", { hasText: zeroSku })).toBeVisible();
      await expect(page.locator("tr", { hasText: zeroSku })).toContainText("Out of Stock");

      const pickerExportStatus = await page.evaluate(async () => {
        const resp = await fetch("/api/admin/inventory/export");
        return resp.status;
      });
      expect(pickerExportStatus).toBe(403);

      await page.getByRole("banner").getByRole("button", { name: /sign out/i }).click();
      await expect(page).toHaveURL(/\/admin\/login\?reason=signed_out$/);

      // 2. STORE_MANAGER search, filters, manual adjustments, and threshold updates
      await loginAdminPortalViaUi(page, SEED_MANAGER_CREDENTIALS);
      await expect(page).toHaveURL(/\/admin$/);

      await page.goto("/admin/inventory");
      await expect(
        page.getByRole("heading", { name: /inventory & stock-take control/i }),
      ).toBeVisible();

      await page.getByPlaceholder(/search by sku/i).fill(`E2E-INV-`);
      await page.getByRole("button", { name: /^search$/i }).click();
      const unitRow = page.locator("tr", { hasText: unitSku });
      const kgRow = page.locator("tr", { hasText: kgSku });
      const zeroRow = page.locator("tr", { hasText: zeroSku });
      await expect(unitRow).toBeVisible();
      await expect(kgRow).toBeVisible();
      await expect(zeroRow).toBeVisible();

      // Out of stock filter + clear filters
      await page.getByLabel(/out of stock only/i).check();
      await expect(zeroRow).toBeVisible();
      await expect(unitRow).toHaveCount(0);
      await page.getByRole("button", { name: /clear filters/i }).click();
      await page.getByPlaceholder(/search by sku/i).fill(`E2E-INV-`);
      await page.getByRole("button", { name: /^search$/i }).click();
      await expect(unitRow).toBeVisible();

      // RESTOCK +5 on unitSku (20 -> 25, version 1 -> 2)
      await unitRow.getByRole("button", { name: /^adjust$/i }).click();
      const adjustDialog = page.getByRole("dialog", { name: /adjust stock & threshold/i });
      await adjustDialog.getByLabel(/quantity change/i).fill("5");
      await adjustDialog.getByLabel(/audit note/i).fill("Morning crate");
      await adjustDialog.getByRole("button", { name: /save adjustment/i }).click();
      await expect(page.getByRole("status")).toContainText(`Updated ${unitSku}`);
      await expect(unitRow).toContainText("25.000");

      // DAMAGE -3 on unitSku (25 -> 22, version 2 -> 3)
      await unitRow.getByRole("button", { name: /^adjust$/i }).click();
      const dmgDialog = page.getByRole("dialog", { name: /adjust stock & threshold/i });
      await dmgDialog.getByLabel(/movement reason/i).selectOption("DAMAGE");
      await dmgDialog.getByLabel(/quantity change/i).fill("-3");
      await dmgDialog.getByLabel(/audit note/i).fill("Damaged cartons");
      await dmgDialog.getByRole("button", { name: /save adjustment/i }).click();
      await expect(unitRow).toContainText("22.000");

      // STOCK_TAKE_COUNT + threshold update on kgSku (8.500 -> 6.250, threshold 3.000 -> 4.000)
      await kgRow.getByRole("button", { name: /^adjust$/i }).click();
      const kgDialog = page.getByRole("dialog", { name: /adjust stock & threshold/i });
      await kgDialog.getByLabel(/operation mode/i).selectOption("STOCK_TAKE_COUNT");
      const kgCountedInput = kgDialog.getByLabel(/counted on-hand stock/i);
      await kgCountedInput.clear();
      await kgCountedInput.fill("6.250");
      await kgDialog.getByLabel(/also update low-stock threshold/i).check();
      const kgThresholdInput = kgDialog.getByLabel(/^low-stock threshold$/i);
      await kgThresholdInput.clear();
      await kgThresholdInput.fill("4.000");
      await kgDialog.getByLabel(/audit note/i).fill("Deli recount");
      await kgDialog.getByRole("button", { name: /save adjustment/i }).click();
      await expect(kgRow).toContainText("6.250");
      await expect(kgRow).toContainText("4.000");

      // 3. Stale expected_version conflict + reserved_qty protection
      await unitRow.getByRole("button", { name: /^adjust$/i }).click();
      const staleDialog = page.getByRole("dialog", { name: /adjust stock & threshold/i });
      await expect(staleDialog).toContainText("Version #3");

      // Mutate behind the scenes via API so UI version #3 is stale (22 -> 23, version 3 -> 4)
      const bgAdjust = await adminApiRequest(
        request,
        "POST",
        `/api/v1/admin/inventory/${unitProductId}/adjust`,
        mgrToken,
        { reason: "RESTOCK", delta_qty: "1" },
      );
      expect(bgAdjust.status()).toBe(200);

      await staleDialog.getByLabel(/quantity change/i).fill("2");
      await staleDialog.getByRole("button", { name: /save adjustment/i }).click();
      await expect(staleDialog.getByRole("alert")).toContainText(/updated by another user/i);
      await staleDialog.getByRole("button", { name: /cancel/i }).click();

      // Simulate active customer reservation of 5 units on unitSku
      setInventoryDbState(unitSku, "23.000", "5.000");
      await page.getByRole("button", { name: /^refresh$/i }).click();
      await expect(unitRow).toContainText("23.000");
      await expect(unitRow).toContainText("5.000");
      await expect(unitRow).toContainText("18.000");

      // Client-side reserved floor prevents reducing on_hand below reserved (5.000)
      await unitRow.getByRole("button", { name: /^adjust$/i }).click();
      const floorDialog = page.getByRole("dialog", { name: /adjust stock & threshold/i });
      await floorDialog.getByLabel(/operation mode/i).selectOption("STOCK_TAKE_COUNT");
      const floorCountInput = floorDialog.getByLabel(/counted on-hand stock/i);
      await floorCountInput.clear();
      await floorCountInput.fill("3");
      await floorDialog.getByRole("button", { name: /save adjustment/i }).click();
      await expect(floorDialog.getByRole("alert")).toContainText(/reserved quantity \(5\.000\)/i);
      await floorDialog.getByRole("button", { name: /cancel/i }).click();

      // 4. Movement History Ledger filtering
      await unitRow.getByRole("button", { name: /^history$/i }).click();
      const historyDialog = page.getByRole("dialog", { name: /stock movement ledger/i });
      await expect(historyDialog.getByText("Morning crate")).toBeVisible();
      await expect(historyDialog.getByText("Damaged cartons")).toBeVisible();
      await historyDialog.getByLabel(/filter by reason/i).selectOption("DAMAGE");
      await expect(historyDialog.getByText("Damaged cartons")).toBeVisible();
      await expect(historyDialog.getByText("Morning crate")).toHaveCount(0);
      await historyDialog.getByRole("button", { name: /done/i }).click();

      // 5. Stock-Take CSV Export & Atomic Bulk CSV Import
      const [csvDownload] = await Promise.all([
        page.waitForEvent("download"),
        page.getByRole("button", { name: /export stock-take csv/i }).click(),
      ]);
      expect(csvDownload.suggestedFilename()).toBe("inventory-stock-take.csv");

      const exportResp = await page.request.get(
        `/api/admin/inventory/export?q=${encodeURIComponent(`E2E-INV-`)}`,
      );
      expect(exportResp.status()).toBe(200);
      expect(exportResp.headers()["content-type"]).toContain("text/csv");
      const exportedCsv = await exportResp.text();
      expect(exportedCsv).toContain(`${unitSku},23.000,`);
      expect(exportedCsv).toContain(`${kgSku},6.250,4.000,STOCK_TAKE,`);
      expect(exportedCsv).toContain(`${zeroSku},0.000,`);

      await page.getByRole("button", { name: /bulk csv stock-take/i }).click();
      const csvDialog = page.getByRole("dialog", { name: /bulk csv stock-take import/i });
      const fileInput = csvDialog.getByLabel(/csv stock-take file/i);

      // Extra column rejected cleanly (422)
      await fileInput.setInputFiles({
        name: "extra-cols.csv",
        mimeType: "text/csv",
        buffer: Buffer.from(`sku,counted_qty\n${unitSku},25,unexpected\n`),
      });
      await csvDialog.getByRole("button", { name: /import csv/i }).click();
      await expect(csvDialog.getByRole("alert")).toContainText(/extra column/i);

      // Contradictory RESTOCK negative delta rejected atomically (row 2 kgSku untouched)
      await fileInput.setInputFiles({
        name: "contradictory.csv",
        mimeType: "text/csv",
        buffer: Buffer.from(
          `sku,counted_qty,reason\n${unitSku},18,RESTOCK\n${kgSku},10.000,RESTOCK\n`,
        ),
      });
      await csvDialog.getByRole("button", { name: /import csv/i }).click();
      await expect(csvDialog.getByRole("alert")).toContainText(unitSku);
      await expect(csvDialog.getByRole("alert")).toContainText(/RESTOCK/i);
      expect(inspectInventoryDbState(kgSku).on_hand_qty).toBe("6.250");

      // Below reserved rejected atomically (409 STOCK_BELOW_RESERVED)
      await fileInput.setInputFiles({
        name: "below-reserved.csv",
        mimeType: "text/csv",
        buffer: Buffer.from(`sku,counted_qty\n${unitSku},2\n${kgSku},9.000\n`),
      });
      await csvDialog.getByRole("button", { name: /import csv/i }).click();
      await expect(csvDialog.getByRole("alert")).toContainText(/reserved/i);
      expect(inspectInventoryDbState(kgSku).on_hand_qty).toBe("6.250");

      // Valid mixed CSV: unitSku 23->26 (RESTOCK), kgSku 6.250->5.000 (DAMAGE), zeroSku 0->0 (skipped no-op)
      await fileInput.setInputFiles({
        name: "valid-stock-take.csv",
        mimeType: "text/csv",
        buffer: Buffer.from(
          "sku,counted_qty,low_stock_threshold,reason,note\n" +
            `${unitSku},26,,RESTOCK,Pallet delivery\n` +
            `${kgSku},5.000,,DAMAGE,Trimmed rind\n` +
            `${zeroSku},0,,STOCK_TAKE,Empty shelf verified\n`,
        ),
      });
      await csvDialog.getByRole("button", { name: /import csv/i }).click();

      await expect(
        page.getByRole("status").filter({ hasText: /imported stock-take batch/i }),
      ).toContainText(/3 SKUs processed, 2 adjusted, 1 skipped/i);
      await expect(page.getByText(/Last Batch #.*2 adjusted · 1 skipped/i)).toBeVisible();
      await expect(unitRow).toContainText("26.000");
      await expect(kgRow).toContainText("5.000");

      // Verify zeroSku skipped row created ZERO movements
      await zeroRow.getByRole("button", { name: /^history$/i }).click();
      const zeroHistoryDialog = page.getByRole("dialog", { name: /stock movement ledger/i });
      await expect(zeroHistoryDialog.getByText(/0 total movements/i)).toBeVisible();
      await zeroHistoryDialog.getByRole("button", { name: /done/i }).click();

      // Verify unitSku latest movement shows #batchId reference
      await unitRow.getByRole("button", { name: /^history$/i }).click();
      const unitHistoryDialog = page.getByRole("dialog", { name: /stock movement ledger/i });
      await expect(unitHistoryDialog.getByText("Pallet delivery")).toBeVisible();
      await expect(unitHistoryDialog.getByText("+3.000")).toBeVisible();
      await unitHistoryDialog.getByRole("button", { name: /done/i }).click();

      // 6. Verify ADMIN full access on /admin/inventory
      await page.getByRole("banner").getByRole("button", { name: /sign out/i }).click();
      await expect(page).toHaveURL(/\/admin\/login\?reason=signed_out$/);
      await loginAdminPortalViaUi(page, SEED_ADMIN_CREDENTIALS);
      await expect(page).toHaveURL(/\/admin$/);

      await page.goto("/admin/inventory");
      await expect(page.getByRole("button", { name: /bulk csv stock-take/i })).toBeVisible();
      await expect(page.getByRole("button", { name: /export stock-take csv/i })).toBeVisible();
    } finally {
      try {
        const snap = inspectInventoryDbState(unitSku);
        setInventoryDbState(unitSku, snap.on_hand_qty, "0.000");
      } catch {
        // Ignore cleanup if product creation failed before inventory row existed.
      }
    }
  });
});
