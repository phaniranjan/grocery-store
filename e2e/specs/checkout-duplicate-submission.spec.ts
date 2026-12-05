import { expect, test } from "../fixtures/auth.fixture";
import { prepareCollectionCheckout } from "../fixtures/checkout.fixture";
import {
  inspectCustomerDbState,
  inspectInventoryDbState,
  inspectPromoDbState,
  inspectSlotDbState,
  onlyItem,
} from "../fixtures/db.fixture";
import { SEED_PRODUCTS, SEED_PROMOS } from "../fixtures/test-data";

const toQtyMillis = (value: string): number => Math.round(Number(value) * 1000);
const toEurCents = (value: string): number => Math.round(Number(value) * 100);

test.describe("P0: Duplicate Order & Payment Submission", () => {
  test("preserves Idempotency-Key across failed response retry, rejects post-clear duplicates, and prevents duplicate payment capture", async ({
    page,
    authenticatedCustomer,
  }) => {
    const sku = SEED_PRODUCTS.gingerBeer.sku;
    const { slotId, totalAmount } = await prepareCollectionCheckout(page, {
      productName: SEED_PRODUCTS.gingerBeer.name,
      quantity: 3,
      promoCode: SEED_PROMOS.fresh10,
    });

    const initialInv = inspectInventoryDbState(sku);
    const initialSlot = inspectSlotDbState(slotId);
    const initialPromo = inspectPromoDbState(SEED_PROMOS.fresh10);

    // Simulate the server committing Tx1->PhaseB->Tx2 on the first submit while the
    // client loses the HTTP response, forcing an automatic UI retry with the SAME Idempotency-Key.
    let interceptedFirst = false;
    let firstIdempotencyKey = "";
    await page.route("**/api/checkout/confirm", async (route) => {
      if (!interceptedFirst && route.request().method() === "POST") {
        interceptedFirst = true;
        firstIdempotencyKey = route.request().headers()["idempotency-key"] ?? "";
        const realResp = await route.fetch();
        expect(realResp.status()).toBe(201);
        await route.abort("failed");
        return;
      }
      await route.continue();
    });

    const placeOrderBtn = page.getByRole("button", { name: "Place Order & Pay" });
    await expect(placeOrderBtn).toBeEnabled();
    await placeOrderBtn.click();

    await expect(
      page.getByText("Network error while placing order. Your attempt key is preserved for retry."),
    ).toBeVisible();
    expect(firstIdempotencyKey.length).toBeGreaterThan(0);

    // Mid-retry DB check: server already persisted exactly 1 PENDING_PAYMENT order + 1 hold set.
    const midDb = inspectCustomerDbState(authenticatedCustomer.email);
    expect(midDb.found).toBe(true);
    expect(midDb.cart_item_count).toBe(0);
    const midOrder = onlyItem(midDb.orders, "mid order");
    const midPayment = onlyItem(midDb.payments, "mid payment");
    const midReservation = onlyItem(midDb.reservations, "mid reservation");
    expect(midOrder.status).toBe("PENDING_PAYMENT");
    expect(midPayment.status).toBe("REQUIRES_PAYMENT");
    expect(midReservation.status).toBe("ACTIVE");
    expect(toQtyMillis(midReservation.qty)).toBe(3000);
    expect(midDb.promotion_redemptions).toHaveLength(1);
    expect(inspectSlotDbState(slotId).reserved_count).toBe(initialSlot.reserved_count + 1);

    // Second click reuses the preserved Idempotency-Key and replays the exact same order.
    const replayReqPromise = page.waitForRequest(
      (req) => req.url().includes("/api/checkout/confirm") && req.method() === "POST",
    );
    const replayRespPromise = page.waitForResponse(
      (resp) => resp.url().includes("/api/checkout/confirm") && resp.request().method() === "POST",
    );
    await placeOrderBtn.click();

    const replayReq = await replayReqPromise;
    expect(replayReq.headers()["idempotency-key"]).toBe(firstIdempotencyKey);
    const replayResp = await replayRespPromise;
    expect(replayResp.status()).toBe(201);
    const replayedBody = (await replayResp.json()) as { order_id: string; order_number: string };
    expect(replayedBody.order_id).toBe(midOrder.id);
    expect(replayedBody.order_number).toBe(midOrder.order_number);

    // Also verify direct duplicate API requests (same key -> same 201, new key -> 422 CART_EMPTY).
    const apiDuplicateCheck = await page.evaluate(
      async ({ idemKey, slotUuid, promo }) => {
        const payload = JSON.stringify({
          fulfilment_type: "COLLECTION",
          slot_id: slotUuid,
          promo_code: promo,
        });
        const [sameKeyResp, freshKeyResp] = await Promise.all([
          fetch("/api/checkout/confirm", {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "Idempotency-Key": idemKey,
            },
            body: payload,
          }),
          fetch("/api/checkout/confirm", {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "Idempotency-Key": `fresh-dup-${Date.now()}`,
            },
            body: payload,
          }),
        ]);
        return {
          sameStatus: sameKeyResp.status,
          sameJson: (await sameKeyResp.json()) as { order_id?: string },
          freshStatus: freshKeyResp.status,
        };
      },
      { idemKey: firstIdempotencyKey, slotUuid: slotId, promo: SEED_PROMOS.fresh10 },
    );
    expect(apiDuplicateCheck.sameStatus).toBe(201);
    expect(apiDuplicateCheck.sameJson.order_id).toBe(midOrder.id);
    expect(apiDuplicateCheck.freshStatus).toBe(422);

    // Complete simulated payment AND replay duplicate simulate-payment/sync-payment requests.
    const simulatePayBtn = page.getByRole("button", { name: "Complete Simulated Payment" });
    await expect(simulatePayBtn).toBeVisible();
    await simulatePayBtn.click();
    await expect(page.getByRole("heading", { name: "Order Confirmed" })).toBeVisible();

    const dupPaymentStatuses = await page.evaluate(async (orderId) => {
      const [simResp, syncResp] = await Promise.all([
        fetch(`/api/orders/${orderId}/simulate-payment`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ outcome: "succeeded" }),
        }),
        fetch(`/api/orders/${orderId}/sync-payment`, { method: "POST" }),
      ]);
      return { simStatus: simResp.status, syncStatus: syncResp.status };
    }, midOrder.id);
    expect(dupPaymentStatuses.simStatus).toBe(200);
    expect(dupPaymentStatuses.syncStatus).toBe(200);

    // Final DB verification: single order, single succeeded payment, single stock deduction, single email.
    const finalDb = inspectCustomerDbState(authenticatedCustomer.email);
    const finalOrder = onlyItem(finalDb.orders, "final order");
    const finalPayment = onlyItem(finalDb.payments, "final payment");
    const finalReservation = onlyItem(finalDb.reservations, "final reservation");
    const finalMovement = onlyItem(finalDb.inventory_movements, "final movement");
    const finalOutbox = onlyItem(finalDb.outbox_jobs, "final outbox job");

    expect(finalOrder.status).toBe("CONFIRMED");
    expect(toEurCents(finalOrder.total_amount)).toBe(toEurCents(totalAmount));
    expect(finalPayment.status).toBe("SUCCEEDED");
    expect(toEurCents(finalPayment.amount_captured)).toBe(toEurCents(totalAmount));
    expect(toEurCents(finalPayment.amount_refunded)).toBe(0);
    expect(finalReservation.status).toBe("COMMITTED");
    expect(toQtyMillis(finalMovement.delta_qty)).toBe(-3000);
    expect(finalOutbox.dedupe_key).toBe(`order_confirmed:${midOrder.id}`);

    const finalInv = inspectInventoryDbState(sku);
    expect(toQtyMillis(finalInv.on_hand_qty)).toBe(toQtyMillis(initialInv.on_hand_qty) - 3000);
    expect(toQtyMillis(finalInv.reserved_qty)).toBe(toQtyMillis(initialInv.reserved_qty));
    expect(inspectSlotDbState(slotId).reserved_count).toBe(initialSlot.reserved_count + 1);
    expect(inspectPromoDbState(SEED_PROMOS.fresh10).current_uses).toBe(initialPromo.current_uses + 1);
  });
});
