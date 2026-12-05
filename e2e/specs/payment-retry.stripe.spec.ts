import { expect, test } from "../fixtures/auth.fixture";
import { prepareCollectionCheckout } from "../fixtures/checkout.fixture";
import {
  inspectCustomerDbState,
  inspectInventoryDbState,
  inspectSlotDbState,
  onlyItem,
} from "../fixtures/db.fixture";
import {
  installMockStripeJs,
  queueFakeStripeCreateRule,
  resetFakeStripeServer,
} from "../fixtures/stripe-mock.fixture";
import { SEED_PRODUCTS } from "../fixtures/test-data";

const toQtyMillis = (value: string): number => Math.round(Number(value) * 1000);
const toEurCents = (value: string): number => Math.round(Number(value) * 100);

test.describe("P0: Stripe Payment Failure Followed by Retry", () => {
  test.beforeEach(async () => {
    await resetFakeStripeServer();
  });

  test("card decline preserves PENDING_PAYMENT order and holds; reloading order detail retries and confirms", async ({
    page,
    authenticatedCustomer,
  }) => {
    await installMockStripeJs(page, [
      {
        type: "card_declined",
        message: "Your card was declined. Please verify your card details and try again.",
      },
      { type: "succeed_direct" },
    ]);

    const sku = SEED_PRODUCTS.gingerBeer.sku;
    const { slotId, totalAmount } = await prepareCollectionCheckout(page, {
      productName: SEED_PRODUCTS.gingerBeer.name,
      quantity: 3,
    });

    const initialInv = inspectInventoryDbState(sku);
    const initialSlot = inspectSlotDbState(slotId);

    await page.getByRole("button", { name: "Place Order & Pay" }).click();

    await expect(page.getByTestId("mock-stripe-payment-element")).toBeVisible();
    const payBtn = page.getByRole("button", { name: /^Pay €\d+\.\d{2}$/ });
    await expect(payBtn).toBeEnabled();
    await payBtn.click();

    await expect(
      page.getByText("Your card was declined. Please verify your card details and try again."),
    ).toBeVisible();

    // Verify DB preserves 1 PENDING_PAYMENT order, ACTIVE stock reservation, and slot hold
    const midDb = inspectCustomerDbState(authenticatedCustomer.email);
    expect(midDb.cart_item_count).toBe(0);
    const midOrder = onlyItem(midDb.orders, "mid order");
    const midPayment = onlyItem(midDb.payments, "mid payment");
    const midReservation = onlyItem(midDb.reservations, "mid reservation");
    expect(midOrder.status).toBe("PENDING_PAYMENT");
    expect(midPayment.status).toBe("REQUIRES_PAYMENT");
    expect(toEurCents(midPayment.amount_captured)).toBe(0);
    expect(midReservation.status).toBe("ACTIVE");
    expect(toQtyMillis(midReservation.qty)).toBe(3000);
    expect(inspectSlotDbState(slotId).reserved_count).toBe(initialSlot.reserved_count + 1);

    const midInv = inspectInventoryDbState(sku);
    expect(toQtyMillis(midInv.on_hand_qty)).toBe(toQtyMillis(initialInv.on_hand_qty));
    expect(toQtyMillis(midInv.reserved_qty)).toBe(toQtyMillis(initialInv.reserved_qty) + 3000);

    // Navigate to order details & reload to prove /payment-session recovers the retryable Stripe session
    await page.getByRole("link", { name: "View Order Details" }).click();
    await expect(page).toHaveURL(/\/orders\/[0-9a-f-]+$/);
    await page.reload();

    await expect(page.getByTestId("mock-stripe-payment-element")).toBeVisible();
    const retryPayBtn = page.getByRole("button", { name: /^Pay €\d+\.\d{2}$/ });
    await expect(retryPayBtn).toBeEnabled();
    await retryPayBtn.click();

    await expect(page.getByText("Confirmed", { exact: true }).first()).toBeVisible();
    await expect(page.getByText("Paid", { exact: true }).first()).toBeVisible();

    // Final DB verification: same order confirmed, payment captured once, stock committed cleanly
    const finalDb = inspectCustomerDbState(authenticatedCustomer.email);
    const finalOrder = onlyItem(finalDb.orders, "final order");
    const finalPayment = onlyItem(finalDb.payments, "final payment");
    const finalReservation = onlyItem(finalDb.reservations, "final reservation");
    expect(finalOrder.id).toBe(midOrder.id);
    expect(finalOrder.status).toBe("CONFIRMED");
    expect(finalPayment.status).toBe("SUCCEEDED");
    expect(toEurCents(finalPayment.amount_captured)).toBe(toEurCents(totalAmount));
    expect(finalReservation.status).toBe("COMMITTED");
    expect(finalDb.outbox_jobs).toHaveLength(1);

    const finalInv = inspectInventoryDbState(sku);
    expect(toQtyMillis(finalInv.on_hand_qty)).toBe(toQtyMillis(initialInv.on_hand_qty) - 3000);
    expect(toQtyMillis(finalInv.reserved_qty)).toBe(toQtyMillis(initialInv.reserved_qty));
    expect(inspectSlotDbState(slotId).reserved_count).toBe(initialSlot.reserved_count + 1);
  });

  test("Phase B Stripe 402 rejection atomically cancels pending order and releases slot/stock holds", async ({
    page,
    authenticatedCustomer,
  }) => {
    await installMockStripeJs(page, [{ type: "succeed_direct" }]);
    await queueFakeStripeCreateRule({
      action: "reject_402",
      code: "card_declined",
      message: "Insufficient funds on card.",
    });

    const sku = SEED_PRODUCTS.gingerBeer.sku;
    const { slotId } = await prepareCollectionCheckout(page, {
      productName: SEED_PRODUCTS.gingerBeer.name,
      quantity: 3,
    });

    const initialInv = inspectInventoryDbState(sku);
    const initialSlot = inspectSlotDbState(slotId);

    await page.getByRole("button", { name: "Place Order & Pay" }).click();
    await expect(page.getByText("Insufficient funds on card.")).toBeVisible();

    // Verify atomic Phase B compensation released all slot and inventory holds
    const dbAfterReject = inspectCustomerDbState(authenticatedCustomer.email);
    const rejectedOrder = onlyItem(dbAfterReject.orders, "rejected order");
    const rejectedReservation = onlyItem(dbAfterReject.reservations, "rejected reservation");
    const rejectedIdem = onlyItem(dbAfterReject.idempotency_keys, "rejected idempotency key");
    expect(rejectedOrder.status).toBe("CANCELLED");
    expect(rejectedReservation.status).toBe("RELEASED");
    expect(rejectedIdem.status).toBe("COMPLETED");
    expect(rejectedIdem.response_status).toBe(422);

    const invAfterReject = inspectInventoryDbState(sku);
    expect(toQtyMillis(invAfterReject.on_hand_qty)).toBe(toQtyMillis(initialInv.on_hand_qty));
    expect(toQtyMillis(invAfterReject.reserved_qty)).toBe(toQtyMillis(initialInv.reserved_qty));
    expect(inspectSlotDbState(slotId).reserved_count).toBe(initialSlot.reserved_count);
  });
});
