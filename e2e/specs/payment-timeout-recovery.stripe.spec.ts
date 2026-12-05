import { expect, test } from "../fixtures/auth.fixture";
import { prepareCollectionCheckout } from "../fixtures/checkout.fixture";
import {
  inspectCustomerDbState,
  inspectInventoryDbState,
  inspectSlotDbState,
  onlyItem,
} from "../fixtures/db.fixture";
import {
  inspectFakeStripeServer,
  installMockStripeJs,
  queueFakeStripeCreateRule,
  resetFakeStripeServer,
} from "../fixtures/stripe-mock.fixture";
import { SEED_PRODUCTS } from "../fixtures/test-data";

const toQtyMillis = (value: string): number => Math.round(Number(value) * 1000);
const toEurCents = (value: string): number => Math.round(Number(value) * 100);

test.describe("P1: Payment Timeout & Uncertain Outcome Recovery", () => {
  test.beforeEach(async () => {
    await resetFakeStripeServer();
  });

  test("recovers from Phase B Stripe timeout (remote PI already created) and sync-payment 503 without duplicating orders or intents", async ({
    page,
    authenticatedCustomer,
  }) => {
    await installMockStripeJs(page, [{ type: "succeed_with_sync_503" }]);

    // Stripe succeeds remotely in creating the PaymentIntent, then exceeds STRIPE_TIMEOUT_SECONDS (1.5s)
    await queueFakeStripeCreateRule({
      action: "timeout",
      delay_seconds: 2.2,
      create_remotely: true,
    });

    const sku = SEED_PRODUCTS.gingerBeer.sku;
    const { slotId, totalAmount } = await prepareCollectionCheckout(page, {
      productName: SEED_PRODUCTS.gingerBeer.name,
      quantity: 3,
    });

    const initialInv = inspectInventoryDbState(sku);
    const initialSlot = inspectSlotDbState(slotId);

    const firstConfirmReqPromise = page.waitForRequest(
      (req) => req.url().includes("/api/checkout/confirm") && req.method() === "POST",
    );
    const placeOrderBtn = page.getByRole("button", { name: "Place Order & Pay" });
    await placeOrderBtn.click();

    const firstConfirmReq = await firstConfirmReqPromise;
    const idemKey = firstConfirmReq.headers()["idempotency-key"];
    expect(idemKey).toBeTruthy();

    await expect(
      page.getByText("Unable to confirm payment status with Stripe."),
    ).toBeVisible();

    // Verify uncertain DB state: order + active holds saved, idempotency IN_PROGRESS (503), 1 remote Stripe PI
    const uncertainDb = inspectCustomerDbState(authenticatedCustomer.email);
    const uncertainOrder = onlyItem(uncertainDb.orders, "uncertain order");
    const uncertainReservation = onlyItem(uncertainDb.reservations, "uncertain reservation");
    const uncertainIdem = onlyItem(uncertainDb.idempotency_keys, "uncertain idempotency key");
    expect(uncertainOrder.status).toBe("PENDING_PAYMENT");
    expect(uncertainDb.payments).toHaveLength(0);
    expect(uncertainReservation.status).toBe("ACTIVE");
    expect(uncertainIdem.status).toBe("IN_PROGRESS");
    expect(uncertainIdem.response_status).toBe(503);
    expect(inspectSlotDbState(slotId).reserved_count).toBe(initialSlot.reserved_count + 1);

    const stripeMid = await inspectFakeStripeServer();
    expect(stripeMid.create_calls).toBe(1);
    expect(Object.keys(stripeMid.intents_by_id)).toHaveLength(1);

    // Retry Place Order & Pay -> reuses same Idempotency-Key -> Phase B recovers exact same PI cleanly
    const retryConfirmReqPromise = page.waitForRequest(
      (req) => req.url().includes("/api/checkout/confirm") && req.method() === "POST",
    );
    await placeOrderBtn.click();
    const retryConfirmReq = await retryConfirmReqPromise;
    expect(retryConfirmReq.headers()["idempotency-key"]).toBe(idemKey);

    await expect(page.getByTestId("mock-stripe-payment-element")).toBeVisible();

    // Still only 1 order and 1 PaymentIntent in Fake Stripe (idempotent create)
    const stripeAfterRecovery = await inspectFakeStripeServer();
    expect(Object.keys(stripeAfterRecovery.intents_by_id)).toHaveLength(1);

    // Submit payment; confirm succeeds on Stripe while first /sync-payment hits 503 uncertain
    await page.getByRole("button", { name: /^Pay €\d+\.\d{2}$/ }).click();
    await expect(
      page.getByText("Unable to verify payment status with payment provider."),
    ).toBeVisible();

    const midSyncDb = inspectCustomerDbState(authenticatedCustomer.email);
    const midSyncOrder = onlyItem(midSyncDb.orders, "mid-sync order");
    const midSyncPayment = onlyItem(midSyncDb.payments, "mid-sync payment");
    expect(midSyncOrder.status).toBe("PENDING_PAYMENT");
    expect(midSyncPayment.status).toBe("REQUIRES_PAYMENT");

    // Verify Payment Status recovers cleanly and converges order -> CONFIRMED
    await page.getByRole("button", { name: "Verify Payment Status" }).click();
    await expect(page.getByRole("heading", { name: "Order Confirmed" })).toBeVisible();

    const finalDb = inspectCustomerDbState(authenticatedCustomer.email);
    const finalOrder = onlyItem(finalDb.orders, "final order");
    const finalPayment = onlyItem(finalDb.payments, "final payment");
    const finalReservation = onlyItem(finalDb.reservations, "final reservation");
    const finalIdem = onlyItem(finalDb.idempotency_keys, "final idempotency key");
    expect(finalOrder.id).toBe(uncertainOrder.id);
    expect(finalOrder.status).toBe("CONFIRMED");
    expect(finalPayment.status).toBe("SUCCEEDED");
    expect(toEurCents(finalPayment.amount_captured)).toBe(toEurCents(totalAmount));
    expect(finalReservation.status).toBe("COMMITTED");
    expect(finalIdem.status).toBe("COMPLETED");
    expect(finalIdem.response_status).toBe(201);
    expect(finalDb.outbox_jobs).toHaveLength(1);

    const finalInv = inspectInventoryDbState(sku);
    expect(toQtyMillis(finalInv.on_hand_qty)).toBe(toQtyMillis(initialInv.on_hand_qty) - 3000);
    expect(toQtyMillis(finalInv.reserved_qty)).toBe(toQtyMillis(initialInv.reserved_qty));
    expect(inspectSlotDbState(slotId).reserved_count).toBe(initialSlot.reserved_count + 1);
  });
});
