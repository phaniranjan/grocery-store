import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { expect, test } from "../fixtures/auth.fixture";
import { resolveBackendPython, resolveDatabaseUrl } from "../fixtures/env";
import { loginAdminPortalViaUi, SEED_MANAGER_CREDENTIALS } from "../fixtures/ops.fixture";

const execFileAsync = promisify(execFile);
const OFF_MOCK_ORIGIN = process.env.E2E_OFF_API_BASE_URL?.trim() || "http://127.0.0.1:8003";

function computeValidEan13(prefix12: string): string {
  let sum = 0;
  for (let i = 0; i < 12; i += 1) {
    const digit = Number.parseInt(prefix12[11 - i] ?? "0", 10);
    sum += digit * (i % 2 === 0 ? 3 : 1);
  }
  const check = (10 - (sum % 10)) % 10;
  return `${prefix12}${check}`;
}

test.describe("Admin catalogue enrichment workflow (3G.11)", () => {
  test("stages external data without publishing, applies partial approval, preserves rejected fields, isolates storefront, and writes audit trail", async ({
    page,
    request,
  }) => {
    const suffix = `${Date.now().toString().slice(-6)}`;
    const barcode = computeValidEan13(`539999${suffix}`);
    const sku = `E2E-ENR-${suffix}`;
    const internalName = `E2E Internal Porridge Oats ${suffix}`;
    const proposedName = `External Overwrite Attempt ${suffix}`;
    const proposedIngredients = "100% Irish Wholegrain Rolled Oats (Gluten).";

    // Reset and seed deterministic mock Open Food Facts response
    await request.post(`${OFF_MOCK_ORIGIN}/__test/reset`);
    await request.post(`${OFF_MOCK_ORIGIN}/__test/products/${barcode}`, {
      data: {
        code: barcode,
        product_name_en: proposedName,
        brands: "Flahavan's",
        ingredients_text_en: proposedIngredients,
        allergens_tags: ["en:gluten"],
        labels_tags: ["en:vegetarian"],
        countries_tags: ["en:ireland"],
        countries: "Ireland",
        origins_tags: ["en:ireland"],
        manufacturing_places: "Waterford, Ireland",
        serving_size: "40 g",
        nutriments: {
          "energy-kcal_100g": 374,
          fat_100g: 7.2,
          carbohydrates_100g: 60.1,
          proteins_100g: 12.1,
        },
        image_front_url: "https://images.openfoodfacts.org/images/products/539/test.jpg",
      },
    });

    // 1. Login as Store Manager and create product with validated barcode
    await page.goto("/admin/login");
    await loginAdminPortalViaUi(page, SEED_MANAGER_CREDENTIALS);
    await expect(page).toHaveURL(/\/admin$/);

    await page
      .getByRole("navigation", { name: /operations navigation/i })
      .getByRole("link", { name: /catalogue/i })
      .click();
    await expect(page).toHaveURL(/\/admin\/catalogue$/);

    await page.getByRole("button", { name: /new product/i }).click();
    const createDialog = page.getByRole("dialog", { name: /create product/i });
    await createDialog.getByLabel(/product name/i).fill(internalName);
    await createDialog.getByLabel(/^sku$/i).fill(sku);
    await createDialog.getByLabel(/^barcode/i).fill(barcode);

    const catSelect = createDialog.getByLabel(/^category$/i);
    const firstCatVal = await catSelect.locator("option").nth(1).getAttribute("value");
    await catSelect.selectOption(firstCatVal!);

    const vatSelect = createDialog.getByLabel(/^vat category$/i);
    const firstVatVal = await vatSelect.locator("option").nth(1).getAttribute("value");
    await vatSelect.selectOption(firstVatVal!);

    await createDialog.getByLabel(/unit label/i).fill("500g");
    await createDialog.getByLabel(/retail price incl\. vat/i).fill("2.85");
    await createDialog.getByLabel(/initial stock qty/i).fill("12.000");
    await createDialog.getByRole("button", { name: /save product/i }).click();
    await expect(page.locator("tr", { hasText: internalName })).toBeVisible();

    // 2. Navigate to Enrichment Review tab and stage lookup
    await page.getByRole("tab", { name: /enrichment review/i }).click();
    await page.getByLabel(/ean-8 \/ upc-a \/ ean-13 barcode/i).fill(barcode);
    await page.getByRole("button", { name: /fetch & stage/i }).click();

    const reviewSection = page.getByRole("region", { name: /field-level review/i });
    await expect(reviewSection).toBeVisible();
    await expect(reviewSection.getByText("Irish Market")).toBeVisible();

    // 3. Before approval, customer catalogue MUST still show ONLY internal name and NO unapproved ingredients
    await page.goto(`/catalogue?q=${encodeURIComponent(sku)}`);
    await page.getByRole("link", { name: internalName }).click();
    await expect(page.getByRole("heading", { name: internalName })).toBeVisible();
    await expect(page.getByText(proposedIngredients)).toHaveCount(0);

    // 4. Return to enrichment review, approve ingredients + nutrition + brand, reject name
    await page.goto("/admin/catalogue");
    await page.getByRole("tab", { name: /enrichment review/i }).click();
    const queueRegion = page.getByRole("region", { name: /staged catalogue enrichments/i });
    const stagedRow = queueRegion.locator("tr", { hasText: barcode });
    await expect(stagedRow).toBeVisible();
    await stagedRow.getByRole("button", { name: /review fields/i }).click();

    await page
      .getByTestId("enrichment-field-ingredients_text")
      .getByRole("button", { name: /^approve$/i })
      .click();
    await page
      .getByTestId("enrichment-field-nutrition_info")
      .getByRole("button", { name: /^approve$/i })
      .click();
    await page
      .getByTestId("enrichment-field-brand")
      .getByRole("button", { name: /^approve$/i })
      .click();
    await page
      .getByTestId("enrichment-field-name")
      .getByRole("button", { name: /^reject$/i })
      .click();

    await page.getByRole("button", { name: /apply selected decisions/i }).click();
    await expect(page.getByText(/PARTIALLY_APPROVED/i)).toBeVisible();

    // 5. Customer storefront reflects approved values, while rejected internal name stays intact
    await page.goto(`/catalogue?q=${encodeURIComponent(sku)}`);
    await expect(page.getByText(proposedName)).toHaveCount(0);
    await page.getByRole("link", { name: internalName }).click();
    await expect(page.getByRole("heading", { name: internalName })).toBeVisible();
    await expect(page.getByText("Flahavan's")).toBeVisible();
    await expect(page.getByText(proposedIngredients)).toBeVisible();
    await expect(page.getByRole("heading", { name: "Nutrition" })).toBeVisible();
    await expect(page.getByText("374 kcal")).toBeVisible();

    // 6. Verify immutable PostgreSQL audit records capture staging and field decisions without raw payload
    const python = resolveBackendPython();
    const dbUrl = resolveDatabaseUrl().replace("postgresql+asyncpg://", "postgresql://");
    const { stdout } = await execFileAsync(python, [
      "-c",
      `
import asyncio, asyncpg, json
async def main():
    conn = await asyncpg.connect(${JSON.stringify(dbUrl)})
    rows = await conn.fetch(
        "SELECT action, after_state FROM audit_logs WHERE after_state->>'barcode' = $1 ORDER BY created_at ASC",
        ${JSON.stringify(barcode)},
    )
    await conn.close()
    print(json.dumps([{"action": r["action"], "after": json.loads(r["after_state"])} for r in rows]))
asyncio.run(main())
      `,
    ]);
    const auditEntries = JSON.parse(stdout) as Array<{ action: string; after: Record<string, unknown> }>;
    expect(auditEntries.map((e) => e.action)).toContain("CATALOGUE_ENRICHMENT_STAGED");
    expect(auditEntries.map((e) => e.action)).toContain("CATALOGUE_ENRICHMENT_REVIEWED");
    for (const entry of auditEntries) {
      expect(entry.after).not.toHaveProperty("raw_snapshot");
    }
  });
});
