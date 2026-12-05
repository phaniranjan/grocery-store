import { expect, test } from "../fixtures/auth.fixture";
import {
  addProductFromCatalogue,
  selectFirstAvailableSlot,
} from "../fixtures/checkout.fixture";
import { SEED_PRODUCTS } from "../fixtures/test-data";

test.describe("Collection Checkout, Simulated Payment & Cancellation", () => {
  test("guest merges cart on registration, places collection order, pays locally, and cancels", async ({
    page,
    customerCredentials,
  }) => {
    // 1. Add enough quantity to exceed EUR 15.00 minimum order (3 x EUR 6.40 = EUR 19.20)
    await page.goto("/catalogue");
    await addProductFromCatalogue(page, SEED_PRODUCTS.gingerBeer.name, 3);

    await page.goto("/cart");
    await expect(
      page.getByRole("heading", { name: SEED_PRODUCTS.gingerBeer.name, exact: true }),
    ).toBeVisible();
    await page.getByRole("link", { name: "Sign in to Checkout" }).click();
    await expect(page).toHaveURL(/\/account\?next=(?:%2F|\/)checkout/);

    // 2. Register new customer account and verify guest cart merges to checkout
    await page.getByRole("button", { name: "Create Account" }).click();
    await page.getByLabel("First name").fill(customerCredentials.firstName);
    await page.getByLabel("Last name").fill(customerCredentials.lastName);
    await page.getByLabel("Email address").fill(customerCredentials.email);
    await page.getByLabel("Password").fill(customerCredentials.password);
    await page.getByLabel("Mobile phone (Ireland)").fill(customerCredentials.phone);
    await page.getByRole("button", { name: "Create Account & Sync Cart" }).click();

    await expect(page).toHaveURL(/\/checkout/);
    await expect(
      page.getByRole("heading", { name: "Delivery, Slot & Order Review" }),
    ).toBeVisible();

    // 3. Switch to Store Collection, select slot, and place order
    await page.getByRole("radio", { name: /Store Collection/i }).click();
    await selectFirstAvailableSlot(page, "COLLECTION");

    const placeOrderBtn = page.getByRole("button", { name: "Place Order & Pay" });
    await expect(placeOrderBtn).toBeEnabled();
    await placeOrderBtn.click();

    // 4. Complete LOCAL_SIMULATED payment and verify pickup code
    const simulatePayBtn = page.getByRole("button", { name: "Complete Simulated Payment" });
    await expect(simulatePayBtn).toBeVisible();
    const orderNumberHeading = await page.getByRole("heading", { level: 1 }).textContent();
    expect(orderNumberHeading).toBeTruthy();

    await simulatePayBtn.click();
    await expect(page.getByRole("heading", { name: "Order Confirmed" })).toBeVisible();
    await expect(page.getByText("Click & Collect Pickup Code")).toBeVisible();

    // 5. Verify /orders list and /orders/[orderId] detail, then self-cancel before cutoff
    await page.getByRole("link", { name: "View Order Details" }).click();
    await expect(page).toHaveURL(/\/orders\/[0-9a-f-]+$/);
    await expect(page.getByText("Confirmed", { exact: true }).first()).toBeVisible();
    const expectedTotal = (
      await page.locator("dl div").filter({ hasText: /^Total/ }).locator("dd").textContent()
    )?.trim();
    expect(expectedTotal).toMatch(/^€\d+\.\d{2}$/);

    await page.getByRole("link", { name: /Back to Orders/i }).click();
    await expect(page).toHaveURL(/\/orders$/);
    await expect(page.getByRole("link", { name: orderNumberHeading!.trim() })).toBeVisible();
    await page.getByRole("link", { name: "View Order" }).first().click();
    await expect(page).toHaveURL(/\/orders\/[0-9a-f-]+$/);

    await page.getByRole("button", { name: "Cancel Order" }).click();
    await page.getByLabel("Cancellation reason (optional)").fill("Plans changed in E2E test");
    await page.getByRole("button", { name: "Confirm Cancellation" }).click();

    await expect(page.getByText("This order has been cancelled.")).toBeVisible();
    await expect(page.getByText("Cancelled", { exact: true }).first()).toBeVisible();

    // Verify payment totals and refund ledger reflect a full confirmed refund
    const paymentHeading = page.getByText("Payment", { exact: true });
    const paymentSection = paymentHeading.locator("xpath=ancestor::div[2]");
    await expect(paymentSection.getByText("Refunded", { exact: true }).first()).toBeVisible();
    await expect(
      paymentSection.locator("div").filter({ hasText: /^Refunded/ }).getByText(expectedTotal!),
    ).toBeVisible();

    const refundRow = paymentSection.getByRole("listitem").first();
    await expect(refundRow.getByText(`Refund ${expectedTotal}`)).toBeVisible();
    await expect(refundRow.getByText("Refunded", { exact: true })).toBeVisible();
    await expect(refundRow.getByText("CUSTOMER_SELF_CANCEL")).toBeVisible();
  });
});
