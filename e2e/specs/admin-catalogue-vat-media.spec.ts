import { expect, test } from "../fixtures/auth.fixture";
import {
  loginAdminPortalViaUi,
  SEED_ADMIN_CREDENTIALS,
  SEED_MANAGER_CREDENTIALS,
} from "../fixtures/ops.fixture";

// Valid 1x1 RGB PNG payloads generated with CRC32 + zlib
const PNG_GREEN_1X1 = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGMQW+wFAAHWAQSeqOZrAAAAAElFTkSuQmCC",
  "base64",
);
const PNG_BLUE_1X1 = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGMQYPgPAAEDAQB0bK7EAAAAAElFTkSuQmCC",
  "base64",
);

test.describe("Admin catalogue, categories, pricing, VAT, and image lifecycle", () => {
  test("manages categories, products, prices, VAT assignment, visibility, and image upload/replace/delete", async ({
    page,
  }) => {
    const suffix = `${Date.now().toString().slice(-6)}`;
    const deptName = `E2E Pantry ${suffix}`;
    const deleteCatName = `E2E Temp Cat ${suffix}`;
    const productSku = `E2E-CAT-${suffix}`;
    const productName = `E2E Cider Vinegar ${suffix}`;
    const vatCode = `E2E_VAT_${suffix}`;

    await page.goto("/admin/login");
    await loginAdminPortalViaUi(page, SEED_MANAGER_CREDENTIALS);
    await expect(page).toHaveURL(/\/admin$/);

    await page.getByRole("navigation", { name: /operations navigation/i })
      .getByRole("link", { name: /catalogue/i })
      .click();
    await expect(page).toHaveURL(/\/admin\/catalogue$/);
    await expect(page.getByRole("heading", { name: /catalogue management/i })).toBeVisible();

    // 1. Create, edit, and delete category
    await page.getByRole("tab", { name: /^categories/i }).click();
    await page.getByRole("button", { name: /new category/i }).click();
    const catDialog = page.getByRole("dialog", { name: /create category/i });
    await catDialog.getByLabel(/category name/i).fill(deptName);
    await catDialog.getByLabel(/sort order/i).fill("9");
    await catDialog.getByRole("button", { name: /save category/i }).click();
    await expect(page.locator("tr", { hasText: deptName })).toBeVisible();

    await page.getByRole("button", { name: /new category/i }).click();
    const tempCatDialog = page.getByRole("dialog", { name: /create category/i });
    await tempCatDialog.getByLabel(/category name/i).fill(deleteCatName);
    await tempCatDialog.getByRole("button", { name: /save category/i }).click();
    await expect(page.locator("tr", { hasText: deleteCatName })).toBeVisible();
    const tempRow = page.locator("tr", { hasText: deleteCatName });
    await tempRow.getByRole("button", { name: /delete/i }).click();
    await expect(page.locator("tr", { hasText: deleteCatName })).toHaveCount(0);

    // 2. Create product
    await page.getByRole("tab", { name: /^products/i }).click();
    await page.getByRole("button", { name: /new product/i }).click();
    const createDialog = page.getByRole("dialog", { name: /create product/i });
    await createDialog.getByLabel(/product name/i).fill(productName);
    await createDialog.getByLabel(/^sku$/i).fill(productSku);
    await createDialog.getByLabel(/^category$/i).selectOption({ label: deptName });
    const vatSelect = createDialog.getByLabel(/^vat category$/i);
    const zeroVatVal = await vatSelect
      .locator("option", { hasText: "ZERO_0" })
      .getAttribute("value");
    await vatSelect.selectOption(zeroVatVal!);
    await createDialog.getByLabel(/unit label/i).fill("500ml");
    await createDialog.getByLabel(/retail price incl\. vat/i).fill("3.40");
    await createDialog.getByLabel(/initial stock qty/i).fill("8.000");
    await createDialog.getByRole("button", { name: /save product/i }).click();
    await expect(page.locator("tr", { hasText: productName })).toBeVisible();

    // 3. Upload valid PNG, reject invalid SVG, and replace with second PNG
    const productRow = page.locator("tr", { hasText: productName });
    await productRow.getByRole("button", { name: /^image$/i }).click();
    const imageDialog = page.getByRole("dialog", { name: /product image/i });

    await imageDialog.getByLabel(/product image file/i).setInputFiles({
      name: "invalid.svg",
      mimeType: "image/svg+xml",
      buffer: Buffer.from("<svg xmlns='http://www.w3.org/2000/svg'></svg>"),
    });
    await imageDialog.getByRole("button", { name: /upload image/i }).click();
    await expect(imageDialog.getByRole("alert")).toContainText(/only jpeg, png, and webp/i);

    await imageDialog.getByLabel(/product image file/i).setInputFiles({
      name: "vinegar-1.png",
      mimeType: "image/png",
      buffer: PNG_GREEN_1X1,
    });
    await imageDialog.getByRole("button", { name: /upload image/i }).click();
    await expect(imageDialog.getByText(/current path: \/api\/media\/products\//i)).toBeVisible();
    const firstPathText = await imageDialog
      .getByText(/current path:/i)
      .textContent();
    const firstImagePath = firstPathText!.replace(/^Current path:\s*/, "").trim();

    const firstImgFetch = await page.request.get(firstImagePath);
    expect(firstImgFetch.status()).toBe(200);
    expect(firstImgFetch.headers()["content-type"]).toBe("image/png");

    // Replace with second image -> old image URL returns 404
    await imageDialog.getByLabel(/product image file/i).setInputFiles({
      name: "vinegar-2.png",
      mimeType: "image/png",
      buffer: PNG_BLUE_1X1,
    });
    await imageDialog.getByRole("button", { name: /upload image/i }).click();
    await expect(async () => {
      const text = await imageDialog.getByText(/current path:/i).textContent();
      expect(text?.replace(/^Current path:\s*/, "").trim()).not.toBe(firstImagePath);
    }).toPass();

    const secondPathText = await imageDialog
      .getByText(/current path:/i)
      .textContent();
    const secondImagePath = secondPathText!.replace(/^Current path:\s*/, "").trim();
    expect((await page.request.get(firstImagePath)).status()).toBe(404);
    expect((await page.request.get(secondImagePath)).status()).toBe(200);

    await imageDialog.getByRole("button", { name: /^close$/i }).click();

    // 4. Edit price, DRS deposit, and assign VAT category STANDARD_23
    await page.locator("tr", { hasText: productName }).getByRole("button", { name: /price & vat/i }).click();
    const priceDialog = page.getByRole("dialog", { name: /update price & vat/i });
    const retailInput = priceDialog.getByLabel(/retail price incl\. vat/i);
    await retailInput.fill("4.15");
    await priceDialog.getByLabel(/drs deposit/i).fill("0.15");
    const priceVatSelect = priceDialog.getByLabel(/^vat category$/i);
    const stdVatVal = await priceVatSelect
      .locator("option", { hasText: "STANDARD_23" })
      .getAttribute("value");
    await priceVatSelect.selectOption(stdVatVal!);
    await priceDialog.getByRole("button", { name: /save pricing/i }).click();

    const updatedRow = page.locator("tr", { hasText: productName });
    await expect(updatedRow).toContainText("€4.15");
    await expect(updatedRow).toContainText("+€0.15 DRS");
    await expect(updatedRow).toContainText("STANDARD_23");

    // 5. Verify on public storefront: price, VAT, DRS, and uploaded image render cleanly
    await page.goto(`/catalogue?q=${encodeURIComponent(productName)}`);
    const productCard = page
      .locator("div.grid div.grid > div")
      .filter({ has: page.getByRole("heading", { name: productName }) });
    await expect(productCard).toBeVisible();
    await expect(productCard).toContainText("€4.15");
    await expect(productCard).toContainText(/23%/);
    await expect(productCard).toContainText(/0\.15.*DRS/i);
    const storefrontImg = productCard.locator("img");
    await expect(storefrontImg).toBeVisible();
    await expect(storefrontImg).toHaveAttribute("alt", productName);
    await expect(async () => {
      const loaded = await storefrontImg.evaluate(
        (img) => img instanceof HTMLImageElement && img.complete && img.naturalWidth > 0,
      );
      expect(loaded).toBe(true);
    }).toPass();

    // 6. Return to Admin Portal: delete image and hide product from storefront
    await page.goto("/admin/catalogue");
    await page.getByLabel(/search products/i).fill(productName);
    await page.getByRole("button", { name: /^search$/i }).click();
    await expect(page.locator("tr", { hasText: productName })).toBeVisible();

    await page.locator("tr", { hasText: productName }).getByRole("button", { name: /^image$/i }).click();
    const delImgDialog = page.getByRole("dialog", { name: /product image/i });
    await delImgDialog.getByRole("button", { name: /remove image/i }).click();
    await expect(delImgDialog.getByText(/no image assigned yet/i)).toBeVisible();
    expect((await page.request.get(secondImagePath)).status()).toBe(404);
    await delImgDialog.getByRole("button", { name: /^close$/i }).click();

    await page.locator("tr", { hasText: productName }).getByRole("button", { name: /^hide$/i }).click();
    await expect(page.locator("tr", { hasText: productName })).toContainText("Hidden");

    await page.goto(`/catalogue?q=${encodeURIComponent(productName)}`);
    await expect(page.getByRole("heading", { name: productName })).toHaveCount(0);
    await expect(page.getByText(/no products found/i)).toBeVisible();

    // 7. STORE_MANAGER sees VAT categories read-only (and BFF rejects POST /api/admin/tax-categories)
    await page.goto("/admin/catalogue");
    await page.getByRole("tab", { name: /^vat categories/i }).click();
    await expect(page.locator("tr", { hasText: "STANDARD_23" })).toBeVisible();
    await expect(page.getByRole("button", { name: /new vat category/i })).toHaveCount(0);
    const managerVatCreateStatus = await page.evaluate(async (code) => {
      const resp = await fetch("/api/admin/tax-categories", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code, name: "Blocked", rate: "0.1350" }),
      });
      return resp.status;
    }, vatCode);
    expect(managerVatCreateStatus).toBe(403);

    // 8. ADMIN can create VAT categories
    await page.getByRole("banner").getByRole("button", { name: /sign out/i }).click();
    await expect(page).toHaveURL(/\/admin\/login\?reason=signed_out$/);
    await loginAdminPortalViaUi(page, SEED_ADMIN_CREDENTIALS);
    await expect(page).toHaveURL(/\/admin$/);

    await page.goto("/admin/catalogue");
    await page.getByRole("tab", { name: /^vat categories/i }).click();
    await page.getByRole("button", { name: /new vat category/i }).click();
    const vatDialog = page.getByRole("dialog", { name: /create vat category/i });
    await vatDialog.getByLabel(/vat code/i).fill(vatCode);
    await vatDialog.getByLabel(/display name/i).fill(`E2E Reduced ${suffix}`);
    await vatDialog.getByLabel(/rate decimal/i).fill("0.1350");
    await vatDialog.getByRole("button", { name: /save vat category/i }).click();
    const vatRow = page.locator("tr", { hasText: vatCode });
    await expect(vatRow).toBeVisible();
    await expect(vatRow).toContainText("13.5% (0.1350)");
  });
});
