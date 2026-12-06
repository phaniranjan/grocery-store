import { expect, test } from "../fixtures/auth.fixture";
import {
  addProductFromCatalogue,
  fillInlineCheckoutAddress,
  selectFirstAvailableSlot,
} from "../fixtures/checkout.fixture";
import { DUBLIN_DELIVERY_ADDRESS, SEED_PRODUCTS } from "../fixtures/test-data";

test.describe("Customer Journey Validation & Payment Recovery", () => {
  test("validates Irish phone/Eircode, preserves REFUND default on merge, and completes payment after pending verification", async ({
    page,
    customerCredentials,
  }) => {
    // 1. Browse as guest and build cart above EUR 15.00 minimum
    await page.goto("/catalogue");
    await addProductFromCatalogue(page, SEED_PRODUCTS.gingerBeer.name, 3);

    await page.goto("/cart");
    await page.getByRole("link", { name: "Sign in to Checkout" }).click();
    await expect(page).toHaveURL(/\/account\?next=(?:%2F|\/)checkout/);

    // 2. Reject invalid phone cleanly, then register with Irish national mobile + REFUND default
    await page.getByRole("button", { name: "Create Account" }).click();
    await page.getByLabel("First name").fill(customerCredentials.firstName);
    await page.getByLabel("Last name").fill(customerCredentials.lastName);
    await page.getByLabel("Email address").fill(customerCredentials.email);
    await page.getByLabel("Password").fill(customerCredentials.password);
    await page.getByLabel("Mobile phone (Ireland)").fill("123");
    await page.getByRole("button", { name: "Create Account & Sync Cart" }).click();

    await expect(
      page.getByRole("alert").filter({ hasText: /valid Irish/i }),
    ).toBeVisible();
    await expect(page).toHaveURL(/\/account/);

    await page.getByLabel("Mobile phone (Ireland)").fill("087 123 4567");
    await page.getByLabel("Default substitution preference").selectOption("REFUND");
    await page.getByRole("button", { name: "Create Account & Sync Cart" }).click();

    await expect(page).toHaveURL(/\/checkout/);

    // 3. Verify guest item merged with account default REFUND substitution preference
    await page.getByRole("link", { name: "Back to Cart" }).click();
    await expect(page).toHaveURL(/\/cart/);
    await expect(page.getByLabel("Substitution").first()).toHaveValue("REFUND");

    await page.getByRole("link", { name: "Proceed to Checkout" }).click();
    await expect(page).toHaveURL(/\/checkout/);

    // 4. Reject invalid Eircode inline, then complete with valid Dublin address
    await fillInlineAddressWithInvalidEircodeCheck(page);
    await selectFirstAvailableSlot(page, "DELIVERY");

    const placeOrderBtn = page.getByRole("button", { name: "Place Order & Pay" });
    await expect(placeOrderBtn).toBeEnabled();
    await placeOrderBtn.click();

    // 5. Verify pending payment sync preserves PENDING_PAYMENT retryability, then complete payment
    await page.getByRole("button", { name: "Verify Payment Status" }).click();
    await expect(page.getByRole("heading", { name: "Order Updated" })).toBeVisible();
    await expect(page.getByText("PENDING_PAYMENT", { exact: true }).first()).toBeVisible();

    const retryPayBtn = page.getByRole("button", { name: "Complete Simulated Payment" });
    await expect(retryPayBtn).toBeVisible();
    await retryPayBtn.click();

    await expect(page.getByRole("heading", { name: "Order Confirmed" })).toBeVisible();
  });
});

async function fillInlineAddressWithInvalidEircodeCheck(page: import("@playwright/test").Page) {
  await page.getByLabel("Address label").fill(DUBLIN_DELIVERY_ADDRESS.label);
  await page.getByLabel("Eircode").fill("INVALID");
  await page.getByLabel("Address line 1").fill(DUBLIN_DELIVERY_ADDRESS.line_1);
  await page.getByLabel("Address line 2 (optional)").fill(DUBLIN_DELIVERY_ADDRESS.line_2);
  await page.getByLabel("City").fill(DUBLIN_DELIVERY_ADDRESS.city);
  await page.getByLabel("County").fill(DUBLIN_DELIVERY_ADDRESS.county);
  await page.getByLabel("Delivery instructions (optional)").fill(DUBLIN_DELIVERY_ADDRESS.delivery_notes);
  await page.getByRole("button", { name: "Use This Address" }).click();

  await expect(
    page
      .getByRole("alert")
      .filter({ hasText: "Invalid Irish Eircode format (expected e.g. 'D02 X285')." }),
  ).toBeVisible();
  await fillInlineCheckoutAddress(page);
}
