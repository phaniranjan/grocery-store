import { expect, test } from "../fixtures/auth.fixture";
import {
  addProductFromCatalogue,
  fillInlineCheckoutAddress,
  selectFirstAvailableSlot,
} from "../fixtures/checkout.fixture";
import { SEED_PRODUCTS, SEED_PROMOS } from "../fixtures/test-data";

test.describe("Delivery Checkout with Promo & Inline Address", () => {
  test("authenticated customer applies promo code, adds Dublin address, and pays locally", async ({
    page,
    authenticatedCustomer,
  }) => {
    void authenticatedCustomer;

    const initialCartReady = page.waitForResponse(
      (resp) =>
        resp.url().includes("/api/cart") &&
        resp.request().method() === "GET" &&
        resp.status() === 200,
    );
    await page.goto("/catalogue");
    await initialCartReady;
    await addProductFromCatalogue(page, SEED_PRODUCTS.gingerBeer.name, 3);

    await page.goto("/cart");
    await page.getByLabel("Promo code").fill(SEED_PROMOS.fresh10);
    await page.getByRole("button", { name: "Apply" }).click();
    await expect(page.getByText(SEED_PROMOS.fresh10, { exact: true })).toBeVisible();
    await expect(page.getByText("Applied", { exact: true })).toBeVisible();

    await page.getByRole("link", { name: "Proceed to Checkout" }).click();
    await expect(page).toHaveURL(/\/checkout/);

    await fillInlineCheckoutAddress(page);
    await selectFirstAvailableSlot(page, "DELIVERY");

    const placeOrderBtn = page.getByRole("button", { name: "Place Order & Pay" });
    await expect(placeOrderBtn).toBeEnabled();
    await placeOrderBtn.click();

    const simulatePayBtn = page.getByRole("button", { name: "Complete Simulated Payment" });
    await expect(simulatePayBtn).toBeVisible();
    await simulatePayBtn.click();
    await expect(page.getByRole("heading", { name: "Order Confirmed" })).toBeVisible();

    await page.getByRole("link", { name: "View Order Details" }).click();
    await expect(page).toHaveURL(/\/orders\/[0-9a-f-]+$/);
    await expect(page.getByText("Confirmed", { exact: true }).first()).toBeVisible();
    await expect(page.getByText("Home Delivery", { exact: true }).first()).toBeVisible();
  });
});
