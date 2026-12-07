import { expect, test } from "../fixtures/auth.fixture";
import {
  addProductFromCatalogue,
  prepareCollectionCheckout,
  waitForAuthenticatedCatalogueLoad,
} from "../fixtures/checkout.fixture";
import {
  blockOpenSlotsDbState,
  expireOrderReservationsDbState,
  expireSlotCutoffDbState,
  inspectCustomerDbState,
  inspectInventoryDbState,
  inspectSlotDbState,
  onlyItem,
  restoreSlotCutoffDbState,
  restoreUnblockedSlotsDbState,
  setCustomerActiveDbState,
} from "../fixtures/db.fixture";
import { SEED_PRODUCTS } from "../fixtures/test-data";

const toQtyMillis = (value: string): number => Math.round(Number(value) * 1000);
const toEurCents = (value: string): number => Math.round(Number(value) * 100);

test.describe("Customer Journey E2E Closure", () => {
  test("1. reservation expiry during payment blocks completion, releases holds, and provides recovery", async ({
    page,
    authenticatedCustomer,
  }) => {
    const sku = SEED_PRODUCTS.gingerBeer.sku;
    const { slotId } = await prepareCollectionCheckout(page, {
      productName: SEED_PRODUCTS.gingerBeer.name,
      quantity: 3,
    });

    const initialInv = inspectInventoryDbState(sku);
    const initialSlot = inspectSlotDbState(slotId);

    const placeOrderBtn = page.getByRole("button", { name: "Place Order & Pay" });
    await expect(placeOrderBtn).toBeEnabled();
    await placeOrderBtn.click();

    const simulatePayBtn = page.getByRole("button", { name: "Complete Simulated Payment" });
    await expect(simulatePayBtn).toBeVisible();

    const pendingDb = inspectCustomerDbState(authenticatedCustomer.email);
    const order = onlyItem(pendingDb.orders, "pending order");
    const reservation = onlyItem(pendingDb.reservations, "active reservation");
    expect(order.status).toBe("PENDING_PAYMENT");
    expect(reservation.status).toBe("ACTIVE");
    expect(toQtyMillis(inspectInventoryDbState(sku).reserved_qty)).toBe(
      toQtyMillis(initialInv.reserved_qty) + 3000,
    );
    expect(inspectSlotDbState(slotId).reserved_count).toBe(initialSlot.reserved_count + 1);

    // Deterministically expire the order's active stock reservation before simulated payment completes
    const expiredResult = expireOrderReservationsDbState(order.id, 300);
    expect(expiredResult.updated_count).toBe(1);

    await simulatePayBtn.click();

    await expect(
      page.getByRole("alert").filter({
        hasText:
          "Order reservation expired before payment completed; stock and slot holds have been released.",
      }),
    ).toBeVisible();

    // Payment cannot complete once expired, and recovery CTA guides the shopper cleanly
    await expect(simulatePayBtn).toBeDisabled();
    const recoveryLink = page.getByRole("link", { name: "Browse Catalogue to Reorder" });
    await expect(recoveryLink).toBeVisible();

    const expiredDb = inspectCustomerDbState(authenticatedCustomer.email);
    const expiredOrder = onlyItem(expiredDb.orders, "expired order");
    const expiredPayment = onlyItem(expiredDb.payments, "expired payment");
    const expiredRes = onlyItem(expiredDb.reservations, "expired reservation");
    expect(expiredOrder.status).toBe("CANCELLED");
    expect(expiredPayment.status).toBe("CANCELLED");
    expect(expiredRes.status).toBe("EXPIRED");

    const finalInv = inspectInventoryDbState(sku);
    expect(toQtyMillis(finalInv.on_hand_qty)).toBe(toQtyMillis(initialInv.on_hand_qty));
    expect(toQtyMillis(finalInv.reserved_qty)).toBe(toQtyMillis(initialInv.reserved_qty));
    expect(inspectSlotDbState(slotId).reserved_count).toBe(initialSlot.reserved_count);

    await recoveryLink.click();
    await expect(page).toHaveURL(/\/catalogue/);
  });

  test("2. registration password shorter than 10 chars stops submission and creates no account or session", async ({
    page,
    customerCredentials,
  }) => {
    let registerCalls = 0;
    page.on("request", (req) => {
      if (req.url().includes("/api/customer/auth/register") && req.method() === "POST") {
        registerCalls += 1;
      }
    });

    await page.goto("/account");
    await page.getByRole("button", { name: "Create Account" }).click();
    await page.getByLabel("First name").fill(customerCredentials.firstName);
    await page.getByLabel("Last name").fill(customerCredentials.lastName);
    await page.getByLabel("Email address").fill(customerCredentials.email);
    await page.getByLabel("Password").fill("Short1!");
    await page.getByLabel("Mobile phone (Ireland)").fill("087 123 4567");
    await page.getByRole("button", { name: "Create Account & Sync Cart" }).click();

    await expect(
      page.getByRole("alert").filter({ hasText: "Password must be at least 10 characters long." }),
    ).toBeVisible();
    await expect(page).toHaveURL(/\/account/);
    expect(registerCalls).toBe(0);

    const dbState = inspectCustomerDbState(customerCredentials.email);
    expect(dbState.found).toBe(false);

    const authMe = await page.evaluate(async () => {
      const resp = await fetch("/api/customer/auth/me", { cache: "no-store" });
      return resp.json() as Promise<{ authenticated: boolean }>;
    });
    expect(authMe.authenticated).toBe(false);
  });

  test("3. slot unavailability and /api/slots 503 block checkout cleanly with retry recovery", async ({
    page,
    authenticatedCustomer,
  }) => {
    await waitForAuthenticatedCatalogueLoad(page, "/catalogue");
    await addProductFromCatalogue(page, SEED_PRODUCTS.gingerBeer.name, 3);

    await page.goto("/cart");
    await page.getByRole("link", { name: "Proceed to Checkout" }).click();
    await expect(page).toHaveURL(/\/checkout/);

    let blockedIds: string[] = [];
    let forceSlots503 = false;

    try {
      await page.route("**/api/slots**", async (route) => {
        if (forceSlots503) {
          await route.fulfill({
            status: 503,
            contentType: "application/json",
            body: JSON.stringify({
              error: {
                code: "SLOTS_UNAVAILABLE",
                message: "Slot service is temporarily unavailable.",
              },
            }),
          });
          return;
        }
        await route.continue();
      });

      // Part A: All upcoming collection slots unavailable
      blockedIds = blockOpenSlotsDbState("COLLECTION").blocked_slot_ids;

      await page.getByRole("radio", { name: /Store Collection/i }).click();
      await expect(
        page.getByText("No open collection slots are available in the upcoming 7-day window."),
      ).toBeVisible();
      await expect(page.getByRole("button", { name: "Place Order & Pay" })).toBeDisabled();

      // Restore DB slots so retry can recover once 503 clears
      restoreUnblockedSlotsDbState(blockedIds);
      blockedIds = [];

      // Part B: /api/slots returns HTTP 503
      forceSlots503 = true;
      await page.getByRole("button", { name: "Refresh Slots" }).click();

      await expect(
        page.getByRole("alert").filter({ hasText: "Slot service is temporarily unavailable." }),
      ).toBeVisible();
      const retryBtn = page.getByRole("button", { name: "Retry" });
      await expect(retryBtn).toBeVisible();
      await expect(page.getByRole("button", { name: "Place Order & Pay" })).toBeDisabled();

      const dbBeforeRetry = inspectCustomerDbState(authenticatedCustomer.email);
      expect(dbBeforeRetry.cart_item_count).toBe(1);
      expect(dbBeforeRetry.orders).toHaveLength(0);
      expect(dbBeforeRetry.payments).toHaveLength(0);
      expect(dbBeforeRetry.reservations).toHaveLength(0);

      // Part C: Recover cleanly on Retry
      forceSlots503 = false;
      await retryBtn.click();

      const slotGroup = page.getByRole("radiogroup", { name: "Available collection slots" });
      await expect(slotGroup.locator('button[role="radio"]:not([disabled])').first()).toBeVisible();
    } finally {
      if (blockedIds.length > 0) {
        restoreUnblockedSlotsDbState(blockedIds);
      }
      await page.unroute("**/api/slots**").catch(() => undefined);
    }
  });

  test("4a. inactive customer account login shows account status error without creating session", async ({
    page,
    authenticatedCustomer,
  }) => {
    await page.evaluate(async () => {
      await fetch("/api/customer/auth/logout", { method: "POST" });
    });
    const deactivated = setCustomerActiveDbState(authenticatedCustomer.email, false);
    expect(deactivated.is_active).toBe(false);

    await page.goto("/account");
    await page.getByLabel("Email address").fill(authenticatedCustomer.email);
    await page.getByLabel("Password").fill(authenticatedCustomer.password);
    await page.getByRole("button", { name: "Sign In & Sync Cart" }).click();

    await expect(
      page.getByRole("alert").filter({ hasText: "Account is inactive or disabled." }),
    ).toBeVisible();
    await expect(page).toHaveURL(/\/account/);

    const authMe = await page.evaluate(async () => {
      const resp = await fetch("/api/customer/auth/me", { cache: "no-store" });
      return resp.json() as Promise<{ authenticated: boolean }>;
    });
    expect(authMe.authenticated).toBe(false);
  });

  test("4b. order cancellation after fulfilment cutoff is rejected and order remains unchanged", async ({
    page,
    authenticatedCustomer,
  }) => {
    const { slotId } = await prepareCollectionCheckout(page, {
      productName: SEED_PRODUCTS.gingerBeer.name,
      quantity: 3,
    });

    await page.getByRole("button", { name: "Place Order & Pay" }).click();
    await page.getByRole("button", { name: "Complete Simulated Payment" }).click();
    await expect(page.getByRole("heading", { name: "Order Confirmed" })).toBeVisible();

    await page.getByRole("link", { name: "View Order Details" }).click();
    await expect(page).toHaveURL(/\/orders\/[0-9a-f-]+$/);

    // Open cancellation form before cutoff, then age the slot cutoff in PostgreSQL
    await page.getByRole("button", { name: "Cancel Order" }).click();
    await expect(page.getByRole("button", { name: "Confirm Cancellation" })).toBeVisible();

    const cutoffSnapshot = expireSlotCutoffDbState(slotId, 300);
    try {
      await page.getByRole("button", { name: "Confirm Cancellation" }).click();

      await expect(
        page
          .getByRole("alert")
          .filter({ hasText: "Cancellation cutoff time has passed for this fulfilment slot." }),
      ).toBeVisible();

      await expect(page.getByText("Confirmed", { exact: true }).first()).toBeVisible();
      await expect(page.getByRole("button", { name: "Cancel Order" })).toBeDisabled();

      const dbAfter = inspectCustomerDbState(authenticatedCustomer.email);
      const order = onlyItem(dbAfter.orders, "confirmed order");
      const payment = onlyItem(dbAfter.payments, "captured payment");
      const reservation = onlyItem(dbAfter.reservations, "committed reservation");
      expect(order.status).toBe("CONFIRMED");
      expect(payment.status).toBe("SUCCEEDED");
      expect(toEurCents(payment.amount_refunded)).toBe(0);
      expect(reservation.status).toBe("COMMITTED");
      expect(dbAfter.refunds).toHaveLength(0);
    } finally {
      restoreSlotCutoffDbState(slotId, cutoffSnapshot.previous_cutoff_at);
    }
  });
});
