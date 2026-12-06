import { expect, test } from "../fixtures/auth.fixture";
import { addProductFromCatalogue } from "../fixtures/checkout.fixture";
import { E2E_API_ORIGIN, SEED_PRODUCTS } from "../fixtures/test-data";

test.describe("Storefront & Backend Smoke", () => {
  test("backend readiness probe and seeded catalogue SSR render cleanly", async ({
    page,
    request,
  }) => {
    const healthResp = await request.get(`${E2E_API_ORIGIN}/health/ready`);
    expect(healthResp.status()).toBe(200);
    expect(await healthResp.json()).toEqual({ status: "ready", database: "ok" });

    await page.goto("/catalogue");
    await expect(
      page.getByRole("heading", { name: SEED_PRODUCTS.milk.name, exact: true }),
    ).toBeVisible();
    await expect(
      page.getByRole("heading", { name: SEED_PRODUCTS.gingerBeer.name, exact: true }),
    ).toBeVisible();

    for (const item of Object.values(SEED_PRODUCTS)) {
      const img = page.locator(`img[alt="${item.name}"]`);
      await img.scrollIntoViewIfNeeded();
      await expect(img).toBeVisible();
      await expect
        .poll(async () =>
          img.evaluate((el: HTMLImageElement) => el.complete && el.naturalWidth > 0),
        )
        .toBe(true);
    }

    await page.getByRole("link", { name: SEED_PRODUCTS.milk.name, exact: true }).click();
    const detailImg = page.getByRole("img", { name: SEED_PRODUCTS.milk.name, exact: true });
    await expect(detailImg).toBeVisible();
    await expect
      .poll(async () =>
        detailImg.evaluate((el: HTMLImageElement) => el.complete && el.naturalWidth > 0),
      )
      .toBe(true);
  });

  test("guest cart persists across page reload before checkout sign-in", async ({ page }) => {
    await page.goto("/catalogue");
    await addProductFromCatalogue(page, SEED_PRODUCTS.milk.name, 1);

    await page.goto("/cart");
    await expect(
      page.getByRole("heading", { name: SEED_PRODUCTS.milk.name, exact: true }),
    ).toBeVisible();
    const cartImg = page.locator(`img[alt="${SEED_PRODUCTS.milk.name}"]`);
    await expect(cartImg).toBeVisible();
    await expect
      .poll(async () =>
        cartImg.evaluate((el: HTMLImageElement) => el.complete && el.naturalWidth > 0),
      )
      .toBe(true);

    await page.reload();
    await expect(
      page.getByRole("heading", { name: SEED_PRODUCTS.milk.name, exact: true }),
    ).toBeVisible();
    await expect(page.getByRole("link", { name: "Sign in to Checkout" })).toBeVisible();
  });
});
