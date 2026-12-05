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
  resetFakeStripeServer,
} from "../fixtures/stripe-mock.fixture";
import { SEED_PRODUCTS } from "../fixtures/test-data";

const toQtyMillis = (value: string): number => Math.round(Number(value) * 1000);
const toEurCents = (value: string): number => Math.round(Number(value) * 100);

test.describe("P1: 3DS Redirect & Recovery", () => {
  test.beforeEach(async () => {
    await resetFakeStripeServer();
  });

  test("aborted 3DS challenge redirects back to /checkout, recovers payment session, and succeeds on retry", async ({
    page,
    authenticatedCustomer,
  }) => {
    await installMockStripeJs(page, [
      { type: "3ds_redirect_fail" },
      { type: "3ds_redirect_succeed" },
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

    // First attempt triggers cross-origin 3DS redirect failure back to /checkout?order_id=...
    await page.getByRole("button", { name: /^Pay €\d+\.\d{2}$/ }).click();

    await expect(page).toHaveURL(/\/checkout\?order_id=[0-9a-f-]+&redirect_status=requires_payment_method/);
    await expect(
      page.getByText(
        "Payment authentication did not complete. Please verify your details and try again.",
      ),
    ).toBeVisible();
    await expect(page.getByTestId("mock-stripe-payment-element")).toBeVisible();

    // Verify mid-recovery DB consistency: order & active reservations remain intact
    const midDb = inspectCustomerDbState(authenticatedCustomer.email);
    const midOrder = onlyItem(midDb.orders, "mid order");
    const midPayment = onlyItem(midDb.payments, "mid payment");
    const midReservation = onlyItem(midDb.reservations, "mid reservation");
    expect(midOrder.status).toBe("PENDING_PAYMENT");
    expect(midPayment.status).toBe("REQUIRES_PAYMENT");
    expect(midReservation.status).toBe("ACTIVE");
    expect(toQtyMillis(midReservation.qty)).toBe(3000);
    expect(inspectSlotDbState(slotId).reserved_count).toBe(initialSlot.reserved_count + 1);

    const midInv = inspectInventoryDbState(sku);
    expect(toQtyMillis(midInv.reserved_qty)).toBe(toQtyMillis(initialInv.reserved_qty) + 3000);
    expect(toQtyMillis(midInv.on_hand_qty)).toBe(toQtyMillis(initialInv.on_hand_qty));

    // Second attempt passes 3DS challenge and redirects back with succeeded
    await page.getByRole("button", { name: /^Pay €\d+\.\d{2}$/ }).click();

    await expect(page).toHaveURL(/\/checkout\?order_id=[0-9a-f-]+&redirect_status=succeeded/);
    await expect(page.getByRole("heading", { name: "Order Confirmed" })).toBeVisible();
    await expect(page.getByText("Click & Collect Pickup Code")).toBeVisible();

    // Verify final DB state after 3DS recovery
    const finalDb = inspectCustomerDbState(authenticatedCustomer.email);
    const finalOrder = onlyItem(finalDb.orders, "final order");
    const finalPayment = onlyItem(finalDb.payments, "final payment");
    const finalReservation = onlyItem(finalDb.reservations, "final reservation");
    const finalOutbox = onlyItem(finalDb.outbox_jobs, "final outbox job");
    expect(finalOrder.status).toBe("CONFIRMED");
    expect(finalPayment.status).toBe("SUCCEEDED");
    expect(toEurCents(finalPayment.amount_captured)).toBe(toEurCents(totalAmount));
    expect(finalReservation.status).toBe("COMMITTED");
    expect(finalOutbox.dedupe_key).toBe(`order_confirmed:${midOrder.id}`);

    const finalInv = inspectInventoryDbState(sku);
    expect(toQtyMillis(finalInv.on_hand_qty)).toBe(toQtyMillis(initialInv.on_hand_qty) - 3000);
    expect(toQtyMillis(finalInv.reserved_qty)).toBe(toQtyMillis(initialInv.reserved_qty));
    expect(inspectSlotDbState(slotId).reserved_count).toBe(initialSlot.reserved_count + 1);
  });
});
