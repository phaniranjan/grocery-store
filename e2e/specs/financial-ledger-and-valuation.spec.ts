import { expect, test } from "../fixtures/auth.fixture";
import {
  addProductFromCatalogue,
  addProductFromDetailPage,
  fillInlineCheckoutAddress,
  prepareCollectionCheckout,
  selectSlotAndCapturePreview,
  waitForAuthenticatedCatalogueLoad,
} from "../fixtures/checkout.fixture";
import {
  inspectCustomerDbState,
  inspectInventoryValuationDbState,
  onlyItem,
} from "../fixtures/db.fixture";
import {
  adminApiRequest,
  loginStoreManagerToken,
  runOutboxWorkerOnce,
  startMockSesServer,
} from "../fixtures/ops.fixture";
import { SEED_PRODUCTS, SEED_PROMOS } from "../fixtures/test-data";

const toQtyMillis = (value: string): number => Math.round(Number(value) * 1000);
const toEurCents = (value: string): number => Math.round(Number(value) * 100);

interface AdminOrderItemDto {
  id: string;
  sku_snapshot: string;
}

interface AdminOrderDetailDto {
  id: string;
  items: AdminOrderItemDto[];
}

interface AdminRefundResponseDto {
  refund_id: string;
  amount: string;
  status: string;
  payment_status: string;
  amount_captured: string;
  amount_refunded: string;
  remaining_refundable_amount: string;
}

test.describe("3D.4: Financial Consistency — Ledger Balance, Refunds & Inventory Valuation", () => {
  test("verifies order VAT/promo/DRS ledger balance, picking + manual refunds, cap/idempotency, and inventory valuation", async ({
    page,
    request,
    authenticatedCustomer,
  }) => {
    const initialValuation = inspectInventoryValuationDbState();
    const initialBySku = new Map(initialValuation.items.map((item) => [item.sku, item]));

    // 1. Build mixed VAT + DRS + KG basket exceeding WELCOME5 (€20.00 min):
    //    3x Ginger Beer (€6.40 + €0.60 DRS) + 2x Sourdough (€4.20) + 2.000kg Potatoes (€1.90)
    await waitForAuthenticatedCatalogueLoad(page, "/catalogue");
    await addProductFromCatalogue(page, SEED_PRODUCTS.gingerBeer.name, 3);
    await addProductFromCatalogue(page, SEED_PRODUCTS.sourdough.name, 2);
    await addProductFromDetailPage(page, SEED_PRODUCTS.potatoes.name, {
      quantity: "2.000",
      substitutionPref: "ALLOW_SIMILAR",
    });

    await page.goto("/cart");
    await page.getByLabel("Promo code").fill(SEED_PROMOS.welcome5);
    await page.getByRole("button", { name: "Apply" }).click();
    await expect(page.getByText(SEED_PROMOS.welcome5, { exact: true })).toBeVisible();
    await expect(page.getByText("Applied", { exact: true })).toBeVisible();
    await page.getByRole("link", { name: "Proceed to Checkout" }).click();

    await expect(page).toHaveURL(/\/checkout/);
    await fillInlineCheckoutAddress(page);
    await selectSlotAndCapturePreview(page, "DELIVERY", 2);

    await page.getByRole("button", { name: "Place Order & Pay" }).click();
    await expect(page.getByRole("button", { name: "Complete Simulated Payment" })).toBeVisible();

    // Verify pre-payment reservation hold: reserved retail value up by €31.40, on_hand unchanged
    const expectedMerchRetailCents = 3 * 640 + 2 * 420 + 2 * 190; // 3140
    const expectedDepositCents = 3 * 60; // 180
    const reservedValuation = inspectInventoryValuationDbState();
    expect(toEurCents(reservedValuation.total_retail_value_incl_vat_eur)).toBe(
      toEurCents(initialValuation.total_retail_value_incl_vat_eur),
    );
    expect(toEurCents(reservedValuation.total_reserved_retail_value_eur)).toBe(
      toEurCents(initialValuation.total_reserved_retail_value_eur) + expectedMerchRetailCents,
    );

    // 2. Complete simulated payment -> verify cent-exact order + payment ledger & stock valuation commit
    await page.getByRole("button", { name: "Complete Simulated Payment" }).click();
    await expect(page.getByRole("heading", { name: "Order Confirmed" })).toBeVisible();
    await page.getByRole("link", { name: "View Order Details" }).click();
    await expect(page).toHaveURL(/\/orders\/[0-9a-f-]+$/);

    const paidDb = inspectCustomerDbState(authenticatedCustomer.email);
    const order = onlyItem(paidDb.orders, "paid order");
    const payment = onlyItem(paidDb.payments, "captured payment");

    expect(toEurCents(order.subtotal_incl_vat)).toBe(expectedMerchRetailCents);
    expect(toEurCents(order.discount_amount)).toBe(500);
    expect(toEurCents(order.deposit_total)).toBe(expectedDepositCents);

    const discountAllocSum = paidDb.order_items.reduce(
      (sum, item) => sum + toEurCents(item.discount_allocated),
      0,
    );
    const lineVatSum = paidDb.order_items.reduce(
      (sum, item) => sum + toEurCents(item.vat_amount),
      0,
    );
    const lineTotalSum = paidDb.order_items.reduce(
      (sum, item) => sum + toEurCents(item.line_total),
      0,
    );
    expect(discountAllocSum).toBe(toEurCents(order.discount_amount));
    expect(lineVatSum + toEurCents(order.delivery_fee_vat)).toBe(toEurCents(order.vat_total));
    expect(lineTotalSum + toEurCents(order.delivery_fee_incl_vat)).toBe(
      toEurCents(order.total_amount),
    );
    expect(
      toEurCents(order.subtotal_incl_vat) -
        toEurCents(order.discount_amount) +
        toEurCents(order.delivery_fee_incl_vat) +
        toEurCents(order.deposit_total),
    ).toBe(toEurCents(order.total_amount));

    expect(payment.status).toBe("SUCCEEDED");
    expect(toEurCents(payment.amount_authorized)).toBe(toEurCents(order.total_amount));
    expect(toEurCents(payment.amount_captured)).toBe(toEurCents(order.total_amount));
    expect(toEurCents(payment.amount_refunded)).toBe(0);

    const committedValuation = inspectInventoryValuationDbState();
    expect(toEurCents(committedValuation.total_reserved_retail_value_eur)).toBe(
      toEurCents(initialValuation.total_reserved_retail_value_eur),
    );
    expect(toEurCents(committedValuation.total_retail_value_incl_vat_eur)).toBe(
      toEurCents(initialValuation.total_retail_value_incl_vat_eur) - expectedMerchRetailCents,
    );
    expect(toEurCents(committedValuation.total_deposit_liability_eur)).toBe(
      toEurCents(initialValuation.total_deposit_liability_eur) - expectedDepositCents,
    );
    for (const sku of [
      SEED_PRODUCTS.gingerBeer.sku,
      SEED_PRODUCTS.sourdough.sku,
      SEED_PRODUCTS.potatoes.sku,
    ]) {
      const before = initialBySku.get(sku)!;
      const after = committedValuation.items.find((i) => i.sku === sku)!;
      expect(toQtyMillis(after.on_hand_qty) - toQtyMillis(before.on_hand_qty)).toBe(
        toQtyMillis(after.movement_delta_sum) - toQtyMillis(before.movement_delta_sum),
      );
    }

    // 3. Partial fulfilment pick + PACKED -> partial refund & partial inventory return valuation
    const managerToken = await loginStoreManagerToken(request);
    const pickStartResp = await adminApiRequest(
      request,
      "PATCH",
      `/api/v1/admin/orders/${order.id}/status`,
      managerToken,
      { to_status: "PICKING" },
    );
    expect(pickStartResp.status()).toBe(200);
    const pickingOrder = (await pickStartResp.json()) as AdminOrderDetailDto;

    const gingerItem = pickingOrder.items.find(
      (i) => i.sku_snapshot === SEED_PRODUCTS.gingerBeer.sku,
    )!;
    const sourdoughItem = pickingOrder.items.find(
      (i) => i.sku_snapshot === SEED_PRODUCTS.sourdough.sku,
    )!;
    const potatoItem = pickingOrder.items.find(
      (i) => i.sku_snapshot === SEED_PRODUCTS.potatoes.sku,
    )!;

    expect(
      (
        await adminApiRequest(
          request,
          "POST",
          `/api/v1/admin/orders/${order.id}/items/${gingerItem.id}/pick`,
          managerToken,
          { action: "PICKED" },
        )
      ).status(),
    ).toBe(200);
    expect(
      (
        await adminApiRequest(
          request,
          "POST",
          `/api/v1/admin/orders/${order.id}/items/${sourdoughItem.id}/pick`,
          managerToken,
          { action: "PICKED", picked_qty: "1" },
        )
      ).status(),
    ).toBe(200);
    expect(
      (
        await adminApiRequest(
          request,
          "POST",
          `/api/v1/admin/orders/${order.id}/items/${potatoItem.id}/pick`,
          managerToken,
          { action: "PICKED", picked_qty: "1.500", actual_weight_grams: 1500 },
        )
      ).status(),
    ).toBe(200);

    const packResp = await adminApiRequest(
      request,
      "PATCH",
      `/api/v1/admin/orders/${order.id}/status`,
      managerToken,
      { to_status: "PACKED" },
    );
    expect(packResp.status()).toBe(200);

    const packedDb = inspectCustomerDbState(authenticatedCustomer.email);
    const packedPayment = onlyItem(packedDb.payments, "packed payment");
    const pickingRefund = onlyItem(packedDb.refunds, "picking adjustment refund");
    expect(packedPayment.status).toBe("PARTIALLY_REFUNDED");
    expect(toEurCents(packedPayment.amount_refunded)).toBe(toEurCents(pickingRefund.amount));

    // Short-pick returned 1 Sourdough (€4.20) + 0.500kg Potatoes (€0.95) = €5.15 retail value
    const returnedRetailCents = 420 + 95;
    const packedValuation = inspectInventoryValuationDbState();
    expect(toEurCents(packedValuation.total_retail_value_incl_vat_eur)).toBe(
      toEurCents(committedValuation.total_retail_value_incl_vat_eur) + returnedRetailCents,
    );

    // 4. Admin manual partial refund -> Idempotent replay -> Conflict -> Over-cap 422 -> Final full refund
    const idemPartial = `e2e-manual-partial-${order.id}`;
    const manualPartialResp = await adminApiRequest(
      request,
      "POST",
      `/api/v1/admin/orders/${order.id}/refunds`,
      managerToken,
      { amount: "3.00", reason: "Goodwill bruised produce credit" },
      undefined,
      { "Idempotency-Key": idemPartial },
    );
    expect(manualPartialResp.status(), await manualPartialResp.text()).toBe(201);
    const partialJson = (await manualPartialResp.json()) as AdminRefundResponseDto;
    expect(partialJson.status).toBe("SUCCEEDED");
    expect(partialJson.payment_status).toBe("PARTIALLY_REFUNDED");
    expect(toEurCents(partialJson.amount_refunded)).toBe(
      toEurCents(pickingRefund.amount) + 300,
    );

    // Replay same Idempotency-Key returns exact same refund without double charge
    const replayResp = await adminApiRequest(
      request,
      "POST",
      `/api/v1/admin/orders/${order.id}/refunds`,
      managerToken,
      { amount: "3.00", reason: "Goodwill bruised produce credit" },
      undefined,
      { "Idempotency-Key": idemPartial },
    );
    expect(replayResp.status()).toBe(201);
    const replayJson = (await replayResp.json()) as AdminRefundResponseDto;
    expect(replayJson.refund_id).toBe(partialJson.refund_id);

    // Mismatched body with same key -> 422 IDEMPOTENCY_KEY_CONFLICT
    const mismatchIdemResp = await adminApiRequest(
      request,
      "POST",
      `/api/v1/admin/orders/${order.id}/refunds`,
      managerToken,
      { amount: "4.00", reason: "Goodwill bruised produce credit" },
      undefined,
      { "Idempotency-Key": idemPartial },
    );
    expect(mismatchIdemResp.status()).toBe(422);

    // Over-cap refund attempt -> 422 REFUND_EXCEEDS_CAPTURED_AMOUNT
    const remainingCents = toEurCents(partialJson.remaining_refundable_amount);
    const overCapAmount = ((remainingCents + 1) / 100).toFixed(2);
    const overCapResp = await adminApiRequest(
      request,
      "POST",
      `/api/v1/admin/orders/${order.id}/refunds`,
      managerToken,
      { amount: overCapAmount, reason: "Exceeds remaining balance" },
      undefined,
      { "Idempotency-Key": `e2e-manual-overcap-${order.id}` },
    );
    expect(overCapResp.status()).toBe(422);
    const overCapBody = (await overCapResp.json()) as { error: { code: string } };
    expect(overCapBody.error.code).toBe("REFUND_EXCEEDS_CAPTURED_AMOUNT");

    // Final remaining balance manual refund (`amount: null`) -> payment becomes REFUNDED
    const finalManualResp = await adminApiRequest(
      request,
      "POST",
      `/api/v1/admin/orders/${order.id}/refunds`,
      managerToken,
      { amount: null, reason: "Customer full resolution settlement" },
      undefined,
      { "Idempotency-Key": `e2e-manual-final-${order.id}` },
    );
    expect(finalManualResp.status(), await finalManualResp.text()).toBe(201);
    const finalManualJson = (await finalManualResp.json()) as AdminRefundResponseDto;
    expect(finalManualJson.payment_status).toBe("REFUNDED");
    expect(finalManualJson.remaining_refundable_amount).toBe("0.00");
    expect(toEurCents(finalManualJson.amount_refunded)).toBe(
      toEurCents(finalManualJson.amount_captured),
    );

    const settledDb = inspectCustomerDbState(authenticatedCustomer.email);
    const settledPayment = onlyItem(settledDb.payments, "settled payment");
    expect(settledDb.refunds).toHaveLength(3);
    const sumSucceededRefundsCents = settledDb.refunds
      .filter((r) => r.status === "SUCCEEDED")
      .reduce((acc, r) => acc + toEurCents(r.amount), 0);
    expect(sumSucceededRefundsCents).toBe(toEurCents(settledPayment.amount_refunded));
    expect(toEurCents(settledPayment.amount_refunded)).toBe(
      toEurCents(settledPayment.amount_captured),
    );

    // Verify customer storefront UI displays full refunded badge and totals
    await page.getByRole("button", { name: "Refresh Order" }).click();
    const paymentHeading = page.getByText("Payment", { exact: true });
    const paymentSection = paymentHeading.locator("xpath=ancestor::div[2]");
    await expect(paymentSection.getByText("Refunded", { exact: true }).first()).toBeVisible();
    await expect(
      paymentSection.locator("div").filter({ hasText: /^Refunded/ }).getByText(`€${order.total_amount}`),
    ).toBeVisible();

    // 5. Manual inventory adjustments (RESTOCK +2, DAMAGE -1 on Sourdough) update movement sum & valuation
    const sourdoughAfterPack = packedValuation.items.find(
      (i) => i.sku === SEED_PRODUCTS.sourdough.sku,
    )!;
    expect(
      (
        await adminApiRequest(
          request,
          "POST",
          `/api/v1/admin/inventory/${sourdoughAfterPack.product_id}/adjust`,
          managerToken,
          { reason: "RESTOCK", delta_qty: "2.000", note: "Afternoon bakery delivery" },
        )
      ).status(),
    ).toBe(200);
    expect(
      (
        await adminApiRequest(
          request,
          "POST",
          `/api/v1/admin/inventory/${sourdoughAfterPack.product_id}/adjust`,
          managerToken,
          { reason: "DAMAGE", delta_qty: "-1.000", note: "Crushed loaf removed" },
        )
      ).status(),
    ).toBe(200);

    const postAdjustValuation = inspectInventoryValuationDbState();
    const sourdoughFinal = postAdjustValuation.items.find(
      (i) => i.sku === SEED_PRODUCTS.sourdough.sku,
    )!;
    expect(toQtyMillis(sourdoughFinal.on_hand_qty)).toBe(
      toQtyMillis(sourdoughAfterPack.on_hand_qty) + 1000,
    );
    expect(toQtyMillis(sourdoughFinal.movement_delta_sum)).toBe(
      toQtyMillis(sourdoughAfterPack.movement_delta_sum) + 1000,
    );
    expect(toEurCents(postAdjustValuation.total_retail_value_incl_vat_eur)).toBe(
      toEurCents(packedValuation.total_retail_value_incl_vat_eur) + 420,
    );

    // 6. Outbox SES notification dispatch for confirmed, packed, adjustment refund & 2 manual refunds
    const ses = await startMockSesServer();
    try {
      await runOutboxWorkerOnce(ses.endpointUrl);
      const afterWorkerDb = inspectCustomerDbState(authenticatedCustomer.email);
      expect(afterWorkerDb.outbox_jobs).toHaveLength(5);
      for (const job of afterWorkerDb.outbox_jobs) {
        expect(job.status).toBe("SENT");
      }
      const customerEmails = ses.emails.filter((mail) =>
        mail.to.includes(authenticatedCustomer.email),
      );
      expect(customerEmails).toHaveLength(5);
      expect(
        customerEmails.filter((m) => m.subject === `Refund processed for order ${order.order_number}`),
      ).toHaveLength(3);
    } finally {
      await ses.close();
    }
  });

  test("cancelling a confirmed order after a prior partial manual refund refunds only the remaining balance and restores inventory valuation", async ({
    page,
    request,
    authenticatedCustomer,
  }) => {
    const initialValuation = inspectInventoryValuationDbState();

    const { totalAmount } = await prepareCollectionCheckout(page, {
      productName: SEED_PRODUCTS.sourdough.name,
      quantity: 4,
      slotIndex: 3,
    });
    await page.getByRole("button", { name: "Place Order & Pay" }).click();
    await page.getByRole("button", { name: "Complete Simulated Payment" }).click();
    await expect(page.getByRole("heading", { name: "Order Confirmed" })).toBeVisible();
    await page.getByRole("link", { name: "View Order Details" }).click();
    await expect(page).toHaveURL(/\/orders\/[0-9a-f-]+$/);

    const confirmedDb = inspectCustomerDbState(authenticatedCustomer.email);
    const order = onlyItem(confirmedDb.orders, "confirmed order");
    const managerToken = await loginStoreManagerToken(request);

    // Admin issues €2.50 partial manual refund on the CONFIRMED €16.80 order
    const goodwillResp = await adminApiRequest(
      request,
      "POST",
      `/api/v1/admin/orders/${order.id}/refunds`,
      managerToken,
      { amount: "2.50", reason: "Late slot preparation apology credit" },
      undefined,
      { "Idempotency-Key": `e2e-pre-cancel-goodwill-${order.id}` },
    );
    expect(goodwillResp.status(), await goodwillResp.text()).toBe(201);

    // Customer cancels the CONFIRMED PARTIALLY_REFUNDED order -> must refund only remaining €14.30
    await page.getByRole("button", { name: "Cancel Order" }).click();
    await page
      .getByLabel("Cancellation reason (optional)")
      .fill("Cancel after partial goodwill refund");
    await page.getByRole("button", { name: "Confirm Cancellation" }).click();
    await expect(page.getByText("This order has been cancelled.")).toBeVisible();
    await expect(page.getByText("Cancelled", { exact: true }).first()).toBeVisible();

    const cancelledDb = inspectCustomerDbState(authenticatedCustomer.email);
    const cancelledPayment = onlyItem(cancelledDb.payments, "cancelled payment");
    expect(cancelledPayment.status).toBe("REFUNDED");
    expect(toEurCents(cancelledPayment.amount_refunded)).toBe(toEurCents(totalAmount));
    expect(cancelledDb.refunds).toHaveLength(2);
    const refundAmounts = cancelledDb.refunds.map((r) => toEurCents(r.amount)).sort((a, b) => a - b);
    expect(refundAmounts).toEqual([250, toEurCents(totalAmount) - 250]);

    // Inventory retail valuation is fully restored to pre-order baseline
    const finalValuation = inspectInventoryValuationDbState();
    expect(toEurCents(finalValuation.total_retail_value_incl_vat_eur)).toBe(
      toEurCents(initialValuation.total_retail_value_incl_vat_eur),
    );
  });
});
