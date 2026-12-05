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
  });

  test("guest cart persists across page reload before checkout sign-in", async ({ page }) => {
    await page.goto("/catalogue");
    await addProductFromCatalogue(page, SEED_PRODUCTS.milk.name, 1);

    await page.goto("/cart");
    await expect(
      page.getByRole("heading", { name: SEED_PRODUCTS.milk.name, exact: true }),
    ).toBeVisible();

    await page.reload();
    await expect(
      page.getByRole("heading", { name: SEED_PRODUCTS.milk.name, exact: true }),
    ).toBeVisible();
    await expect(page.getByRole("link", { name: "Sign in to Checkout" })).toBeVisible();
  });
});
