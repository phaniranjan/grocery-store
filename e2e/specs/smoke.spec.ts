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

  test("homepage renders hero, Daily Aisles photography, featured groceries, and header search routes cleanly", async ({
    page,
  }) => {
    await page.goto("/");
    await expect(
      page.getByRole("heading", { name: "Fresh groceries, delivered to your door." }),
    ).toBeVisible();
    await expect(page.getByRole("link", { name: "Shop Now" })).toHaveAttribute(
      "href",
      "/catalogue",
    );
    await expect(
      page.getByRole("heading", { name: "Featured groceries", exact: true }),
    ).toBeVisible();

    const editorialImgs = [
      "Abundant fresh produce, artisan sourdough loaf, and orchard fruit on a wooden kitchen table",
      "Selection of fresh seasonal vegetables and produce",
      "Irish milk, free-range eggs, cheese, and dairy essentials",
      "Seasonal market harvest produce crate with orchard apples, kale, carrots, and potatoes",
    ];
    for (const alt of editorialImgs) {
      const img = page.getByRole("img", { name: alt, exact: true });
      await img.scrollIntoViewIfNeeded();
      await expect(img).toBeVisible();
      await expect
        .poll(async () =>
          img.evaluate((el: HTMLImageElement) => el.complete && el.naturalWidth > 0),
        )
        .toBe(true);
    }

    // Header search routes cleanly to /catalogue?q=Milk
    const searchRegion = page.getByRole("search", { name: "Catalogue search" });
    await searchRegion.getByRole("searchbox", { name: "Search catalogue" }).fill("Milk");
    await searchRegion.getByRole("button", { name: "Search catalogue" }).click();
    await expect(page).toHaveURL(/\/catalogue\?q=Milk/);
    await expect(
      page.getByRole("heading", { name: SEED_PRODUCTS.milk.name, exact: true }),
    ).toBeVisible();

    // Daily Aisles department click navigates to department-filtered catalogue
    await page.goto("/");
    await page.getByRole("link", { name: /fresh vegetables/i }).click();
    await expect(page).toHaveURL(/\/catalogue\?category_id=/);
  });
});
