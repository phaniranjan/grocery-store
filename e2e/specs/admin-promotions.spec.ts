import { expect, test } from "../fixtures/auth.fixture";
import {
  addProductFromCatalogue,
  fillInlineCheckoutAddress,
  selectSlotAndCapturePreview,
  waitForAuthenticatedCatalogueLoad,
} from "../fixtures/checkout.fixture";
import { inspectCustomerDbState, onlyItem } from "../fixtures/db.fixture";
import {
  loginAdminPortalViaUi,
  SEED_MANAGER_CREDENTIALS,
  SEED_PICKER_CREDENTIALS,
} from "../fixtures/ops.fixture";
import { SEED_PRODUCTS } from "../fixtures/test-data";

test.describe("3G.8: Admin & Customer Promotions Lifecycle (UI + BFF + PostgreSQL)", () => {
  test.setTimeout(90_000);

  test("enforces PICKER_STAFF 403, creates manager promo, discovers/applies in cart, checks out, and verifies redemption ledger", async ({
    page,
    authenticatedCustomer,
  }) => {
    const promoCode = `E2E3G8${Date.now().toString().slice(-6)}`;

    // 1. PICKER_STAFF must be denied access to /admin/promotions and BFF endpoints
    await page.goto("/admin/promotions");
    await loginAdminPortalViaUi(page, SEED_PICKER_CREDENTIALS);
    await expect(page).toHaveURL(/\/admin\/promotions$/);
    await expect(page.getByRole("heading", { name: /access denied/i })).toBeVisible();
    await expect(page.getByRole("heading", { name: /promotions & vouchers/i })).toHaveCount(0);

    const pickerStatuses = await page.evaluate(async () => {
      const [listResp, postResp] = await Promise.all([
        fetch("/api/admin/promotions"),
        fetch("/api/admin/promotions", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ code: "BLOCKED10" }),
        }),
      ]);
      return { listStatus: listResp.status, postStatus: postResp.status };
    });
    expect(pickerStatuses.listStatus).toBe(403);
    expect(pickerStatuses.postStatus).toBe(403);

    // 2. Sign out picker and sign in as STORE_MANAGER to create a percentage promo
    await page.evaluate(async () => {
      await fetch("/api/auth/logout", { method: "POST" });
    });
    await page.goto("/admin/login?next=/admin/promotions");
    await loginAdminPortalViaUi(page, SEED_MANAGER_CREDENTIALS);
    await expect(page).toHaveURL(/\/admin\/promotions$/);
    await expect(page.getByRole("heading", { name: /promotions & vouchers/i })).toBeVisible();

    await page.getByRole("button", { name: /create promotion/i }).click();
    await page.getByLabel("Promo code", { exact: true }).fill(promoCode.toLowerCase());
    await page.getByLabel("Discount type", { exact: true }).selectOption("PERCENTAGE");
    await page.getByLabel("Discount (%)", { exact: true }).fill("15.00");
    await page.getByLabel("Min order (EUR)", { exact: true }).fill("20.00");
    await page.getByLabel("Max discount cap (EUR)", { exact: true }).fill("5.00");
    await page.getByLabel("Max total uses", { exact: true }).fill("3");
    await page.getByLabel("Max uses per customer", { exact: true }).fill("1");
    await page.getByRole("button", { name: /save promotion/i }).click();

    await expect(page.getByRole("status")).toContainText(
      new RegExp(`Created promotion ${promoCode}`, "i"),
    );

    // 3. Customer adds items (mixed VAT + DRS deposit), discovers offer on /cart, applies & checks out
    await waitForAuthenticatedCatalogueLoad(page, "/catalogue");
    await addProductFromCatalogue(page, SEED_PRODUCTS.gingerBeer.name, 4);

    await page.goto("/cart");
    await expect(page.getByText("Available Offers")).toBeVisible();
    const useOfferBtn = page.getByRole("button", { name: `Use ${promoCode}`, exact: true });
    await expect(useOfferBtn).toBeVisible();
    await useOfferBtn.click();
    await expect(page.getByText("Applied", { exact: true })).toBeVisible();
    // 15% of 25.60 EUR merchandise = 3.84 EUR (strictly excludes DRS deposit)
    await expect(page.getByText("-€3.84")).toBeVisible();

    await page.getByRole("link", { name: "Proceed to Checkout" }).click();
    await expect(page).toHaveURL(/\/checkout/);
    await fillInlineCheckoutAddress(page);
    await selectSlotAndCapturePreview(page, "DELIVERY");
    await page.getByRole("button", { name: "Place Order & Pay" }).click();
    await page.getByRole("button", { name: "Complete Simulated Payment" }).click();
    await expect(page.getByRole("heading", { name: "Order Confirmed" })).toBeVisible();

    const dbState = inspectCustomerDbState(authenticatedCustomer.email);
    const order = onlyItem(dbState.orders, "promo delivery order");
    const redemption = onlyItem(dbState.promotion_redemptions, "promotion redemption");
    expect(redemption.discount_applied_eur).toBe("3.84");
    expect(order.discount_amount).toBe("3.84");

    // 4. STORE_MANAGER inspects redemption ledger and pauses the promo
    await page.goto("/admin/promotions");
    await page.getByLabel(/search promo code/i).fill(promoCode);
    await page.getByRole("button", { name: /^Filter$/i }).click();
    await expect(page.getByRole("heading", { name: promoCode })).toBeVisible();
    await expect(page.getByText(order.order_number)).toBeVisible();
    await expect(page.getByText(authenticatedCustomer.email)).toBeVisible();

    await page.getByRole("button", { name: /pause promotion/i }).click();
    await expect(page.getByRole("status")).toContainText(new RegExp(`Paused ${promoCode}`, "i"));
  });
});
