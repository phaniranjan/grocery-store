import { expect, test } from "../fixtures/auth.fixture";
import { prepareCollectionCheckout } from "../fixtures/checkout.fixture";
import {
  inspectCustomerDbState,
  inspectInventoryDbState,
  inspectSlotDbState,
  onlyItem,
  setInventoryDbState,
  setSlotReservedCountDbState,
} from "../fixtures/db.fixture";
import { SEED_PRODUCTS } from "../fixtures/test-data";

const toQtyMillis = (value: string): number => Math.round(Number(value) * 1000);
const toEurCents = (value: string): number => Math.round(Number(value) * 100);

test.describe("P0: Checkout Slot & Inventory Conflict Handling", () => {
  test("slot capacity exhaustion blocks confirm without leaking orders/stock and recovers cleanly", async ({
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
    let slotRestored = false;

    try {
      // Exhaust chosen slot capacity before customer confirms
      setSlotReservedCountDbState(slotId, initialSlot.max_orders);

      const placeOrderBtn = page.getByRole("button", { name: "Place Order & Pay" });
      await expect(placeOrderBtn).toBeEnabled();
      await placeOrderBtn.click();

      await expect(
        page.getByText("The selected fulfilment slot has reached capacity."),
      ).toBeVisible();

      // Verify zero orders/payments/reservations created and cart remains intact
      const afterConflictDb = inspectCustomerDbState(authenticatedCustomer.email);
      expect(afterConflictDb.cart_item_count).toBe(1);
      expect(afterConflictDb.orders).toHaveLength(0);
      expect(afterConflictDb.payments).toHaveLength(0);
      expect(afterConflictDb.reservations).toHaveLength(0);

      const invAfterConflict = inspectInventoryDbState(sku);
      expect(toQtyMillis(invAfterConflict.on_hand_qty)).toBe(toQtyMillis(initialInv.on_hand_qty));
      expect(toQtyMillis(invAfterConflict.reserved_qty)).toBe(toQtyMillis(initialInv.reserved_qty));
      expect(inspectSlotDbState(slotId).reserved_count).toBe(initialSlot.max_orders);

      // Restore slot capacity and verify retry succeeds cleanly
      setSlotReservedCountDbState(slotId, initialSlot.reserved_count);
      slotRestored = true;

      await placeOrderBtn.click();
      await page.getByRole("button", { name: "Complete Simulated Payment" }).click();
      await expect(page.getByRole("heading", { name: "Order Confirmed" })).toBeVisible();

      const recoveredDb = inspectCustomerDbState(authenticatedCustomer.email);
      expect(recoveredDb.cart_item_count).toBe(0);
      const order = onlyItem(recoveredDb.orders, "recovered order");
      const payment = onlyItem(recoveredDb.payments, "recovered payment");
      const reservation = onlyItem(recoveredDb.reservations, "recovered reservation");
      expect(order.status).toBe("CONFIRMED");
      expect(payment.status).toBe("SUCCEEDED");
      expect(toEurCents(payment.amount_captured)).toBe(toEurCents(order.total_amount));
      expect(reservation.status).toBe("COMMITTED");

      const finalInv = inspectInventoryDbState(sku);
      expect(toQtyMillis(finalInv.on_hand_qty)).toBe(toQtyMillis(initialInv.on_hand_qty) - 3000);
      expect(toQtyMillis(finalInv.reserved_qty)).toBe(toQtyMillis(initialInv.reserved_qty));
      expect(inspectSlotDbState(slotId).reserved_count).toBe(initialSlot.reserved_count + 1);
    } finally {
      if (!slotRestored) {
        setSlotReservedCountDbState(slotId, initialSlot.reserved_count);
      }
    }
  });

  test("inventory shortage during checkout rolls back slot lock and preserves cart", async ({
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

    try {
      // Drop available stock below the cart's requested qty of 3
      setInventoryDbState(sku, "2.000", "0.000");

      const placeOrderBtn = page.getByRole("button", { name: "Place Order & Pay" });
      await expect(placeOrderBtn).toBeEnabled();
      await placeOrderBtn.click();

      await expect(
        page.getByText("One or more cart items do not have sufficient available stock."),
      ).toBeVisible();

      // Verify slot lock and DB entities were cleanly rolled back and cart stayed intact
      const afterConflictDb = inspectCustomerDbState(authenticatedCustomer.email);
      expect(afterConflictDb.cart_item_count).toBe(1);
      expect(afterConflictDb.orders).toHaveLength(0);
      expect(afterConflictDb.payments).toHaveLength(0);
      expect(afterConflictDb.reservations).toHaveLength(0);
      expect(inspectSlotDbState(slotId).reserved_count).toBe(initialSlot.reserved_count);
    } finally {
      setInventoryDbState(sku, initialInv.on_hand_qty, initialInv.reserved_qty);
    }
  });
});
