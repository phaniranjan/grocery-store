import { expect, test } from "../fixtures/auth.fixture";
import {
  addProductFromCatalogue,
  addProductFromDetailPage,
  fillInlineCheckoutAddress,
  selectSlotAndCapturePreview,
  waitForAuthenticatedCatalogueLoad,
} from "../fixtures/checkout.fixture";
import {
  inspectCustomerDbState,
  inspectInventoryDbState,
  onlyItem,
} from "../fixtures/db.fixture";
import {
  adminApiRequest,
  loginStoreManagerToken,
  runOutboxWorkerOnce,
  startMockSesServer,
} from "../fixtures/ops.fixture";
import { SEED_PRODUCTS } from "../fixtures/test-data";

const toQtyMillis = (value: string): number => Math.round(Number(value) * 1000);
const toEurCents = (value: string): number => Math.round(Number(value) * 100);

interface AdminOrderItemDto {
  id: string;
  sku_snapshot: string;
  substitution_pref: string;
}

interface AdminOrderDetailDto {
  id: string;
  order_number: string;
  status: string;
  items: AdminOrderItemDto[];
}

test.describe("3D.3: Fulfilment Lifecycle — Picking, Partial, Substitutions, OOS, Delivery & Notifications", () => {
  test("processes partial pick, substitution, out-of-stock adjustment refund, failed/retried delivery, UI tracking, and outbox emails", async ({
    page,
    request,
    authenticatedCustomer,
  }) => {
    const initialGinger = inspectInventoryDbState(SEED_PRODUCTS.gingerBeer.sku);
    const initialEggs = inspectInventoryDbState(SEED_PRODUCTS.eggs.sku);
    const initialPotatoes = inspectInventoryDbState(SEED_PRODUCTS.potatoes.sku);
    const initialMilk = inspectInventoryDbState(SEED_PRODUCTS.milk.sku);

    // 1. Add 3 distinct items: ALLOW_SIMILAR unit item, REFUND-only unit item, and KG weighted item
    await waitForAuthenticatedCatalogueLoad(page, "/catalogue");
    await addProductFromCatalogue(page, SEED_PRODUCTS.gingerBeer.name, 2);
    await addProductFromDetailPage(page, SEED_PRODUCTS.eggs.name, {
      quantity: "2",
      substitutionPref: "REFUND",
    });
    await addProductFromDetailPage(page, SEED_PRODUCTS.potatoes.name, {
      quantity: "2.000",
      substitutionPref: "ALLOW_SIMILAR",
    });

    // 2. Checkout for Home Delivery & complete simulated payment
    await page.goto("/checkout");
    await expect(
      page.getByRole("heading", { name: "Delivery, Slot & Order Review" }),
    ).toBeVisible();
    await fillInlineCheckoutAddress(page);
    await selectSlotAndCapturePreview(page, "DELIVERY");

    await page.getByRole("button", { name: "Place Order & Pay" }).click();
    await page.getByRole("button", { name: "Complete Simulated Payment" }).click();
    await expect(page.getByRole("heading", { name: "Order Confirmed" })).toBeVisible();

    await page.getByRole("link", { name: "View Order Details" }).click();
    await expect(page).toHaveURL(/\/orders\/[0-9a-f-]+$/);
    await expect(page.getByText("Confirmed", { exact: true }).first()).toBeVisible();

    const confirmedDb = inspectCustomerDbState(authenticatedCustomer.email);
    const order = onlyItem(confirmedDb.orders, "delivery order");
    const managerToken = await loginStoreManagerToken(request);

    // 3. Start picking (CONFIRMED -> PICKING) & verify storefront reflects PICKING
    const startPickResp = await adminApiRequest(
      request,
      "PATCH",
      `/api/v1/admin/orders/${order.id}/status`,
      managerToken,
      { to_status: "PICKING", reason: "Started picking delivery basket" },
    );
    expect(startPickResp.status(), await startPickResp.text()).toBe(200);
    const pickingOrder = (await startPickResp.json()) as AdminOrderDetailDto;

    await page.getByRole("button", { name: "Refresh Order" }).click();
    await expect(page.getByText("Picking", { exact: true }).first()).toBeVisible();

    const gingerItem = pickingOrder.items.find(
      (i) => i.sku_snapshot === SEED_PRODUCTS.gingerBeer.sku,
    )!;
    const eggsItem = pickingOrder.items.find((i) => i.sku_snapshot === SEED_PRODUCTS.eggs.sku)!;
    const potatoItem = pickingOrder.items.find(
      (i) => i.sku_snapshot === SEED_PRODUCTS.potatoes.sku,
    )!;
    expect(gingerItem).toBeDefined();
    expect(eggsItem.substitution_pref).toBe("REFUND");
    expect(potatoItem).toBeDefined();

    // 4. Guard checks: cannot pack while PENDING; cannot substitute REFUND item
    const prematurePackResp = await adminApiRequest(
      request,
      "PATCH",
      `/api/v1/admin/orders/${order.id}/status`,
      managerToken,
      { to_status: "PACKED" },
    );
    expect(prematurePackResp.status()).toBe(409);

    const forbiddenSubResp = await adminApiRequest(
      request,
      "POST",
      `/api/v1/admin/orders/${order.id}/items/${eggsItem.id}/substitute`,
      managerToken,
      { substitute_product_id: initialMilk.product_id, substitute_qty: "2" },
    );
    expect(forbiddenSubResp.status()).toBe(409);

    // 5. Substitute gingerBeer -> cheaper Milk (refund delta €9.10), mark eggs OOS (€5.70), short-pick potatoes 1.5/2.0kg (€0.95)
    const subResp = await adminApiRequest(
      request,
      "POST",
      `/api/v1/admin/orders/${order.id}/items/${gingerItem.id}/substitute`,
      managerToken,
      {
        substitute_product_id: initialMilk.product_id,
        substitute_qty: "2",
        reason: "Ginger beer shelf depleted; substituted with Organic Whole Milk 2L",
      },
    );
    expect(subResp.status(), await subResp.text()).toBe(200);

    const oosResp = await adminApiRequest(
      request,
      "POST",
      `/api/v1/admin/orders/${order.id}/items/${eggsItem.id}/pick`,
      managerToken,
      { action: "OUT_OF_STOCK" },
    );
    expect(oosResp.status(), await oosResp.text()).toBe(200);

    const shortPickResp = await adminApiRequest(
      request,
      "POST",
      `/api/v1/admin/orders/${order.id}/items/${potatoItem.id}/pick`,
      managerToken,
      { action: "PICKED", picked_qty: "1.500", actual_weight_grams: 1500 },
    );
    expect(shortPickResp.status(), await shortPickResp.text()).toBe(200);

    // 6. Pack order -> executes PICKING_ADJUSTMENT partial refund (€9.10 + €5.70 + €0.95 = €15.75)
    const packResp = await adminApiRequest(
      request,
      "PATCH",
      `/api/v1/admin/orders/${order.id}/status`,
      managerToken,
      { to_status: "PACKED", reason: "Packed partial delivery order" },
    );
    expect(packResp.status(), await packResp.text()).toBe(200);

    // Verify customer storefront UI displays substitution, OOS, short-pick weight & partial refund
    await page.getByRole("button", { name: "Refresh Order" }).click();
    await expect(page.getByText("Packed", { exact: true }).first()).toBeVisible();
    await expect(page.getByText("Substituted", { exact: true })).toBeVisible();
    await expect(
      page.getByText(`Substituted with: ${SEED_PRODUCTS.milk.name}`),
    ).toBeVisible();
    await expect(page.getByText(/€9\.10 refund due/)).toBeVisible();
    await expect(page.getByText("Out of Stock", { exact: true })).toBeVisible();
    await expect(page.getByText("Ordered: 2 kg")).toBeVisible();
    await expect(page.getByText("Picked: 1.5 kg")).toBeVisible();
    await expect(page.getByText("Actual weight: 1500 g")).toBeVisible();

    const paymentHeading = page.getByText("Payment", { exact: true });
    const paymentSection = paymentHeading.locator("xpath=ancestor::div[2]");
    await expect(paymentSection.getByText("Partially Refunded", { exact: true })).toBeVisible();
    await expect(
      paymentSection.locator("div").filter({ hasText: /^Refunded/ }).getByText("€15.75"),
    ).toBeVisible();
    await expect(paymentSection.getByText("Refund €15.75")).toBeVisible();
    await expect(paymentSection.getByText("PICKING_ADJUSTMENT")).toBeVisible();

    // Verify DB inventory & financial adjustment consistency
    const packedDb = inspectCustomerDbState(authenticatedCustomer.email);
    const packedPayment = onlyItem(packedDb.payments, "packed payment");
    const adjRefund = onlyItem(packedDb.refunds, "picking adjustment refund");
    const subRecord = onlyItem(packedDb.substitutions, "substitution record");
    expect(packedPayment.status).toBe("PARTIALLY_REFUNDED");
    expect(toEurCents(packedPayment.amount_refunded)).toBe(1575);
    expect(adjRefund.reason).toBe("PICKING_ADJUSTMENT");
    expect(adjRefund.status).toBe("SUCCEEDED");
    expect(toEurCents(adjRefund.amount)).toBe(1575);
    expect(toEurCents(subRecord.refund_delta_eur)).toBe(910);

    expect(toQtyMillis(inspectInventoryDbState(SEED_PRODUCTS.gingerBeer.sku).on_hand_qty)).toBe(
      toQtyMillis(initialGinger.on_hand_qty),
    );
    expect(toQtyMillis(inspectInventoryDbState(SEED_PRODUCTS.eggs.sku).on_hand_qty)).toBe(
      toQtyMillis(initialEggs.on_hand_qty),
    );
    expect(toQtyMillis(inspectInventoryDbState(SEED_PRODUCTS.milk.sku).on_hand_qty)).toBe(
      toQtyMillis(initialMilk.on_hand_qty) - 2000,
    );
    expect(toQtyMillis(inspectInventoryDbState(SEED_PRODUCTS.potatoes.sku).on_hand_qty)).toBe(
      toQtyMillis(initialPotatoes.on_hand_qty) - 1500,
    );

    // 7. Delivery manifest -> Attempt #1 dispatch -> Attempt #1 FAILED -> Attempt #2 re-dispatch -> DELIVERED
    const manifestResp = await adminApiRequest(
      request,
      "GET",
      `/api/v1/admin/deliveries/manifest?slot_id=${order.slot_id}`,
      managerToken,
    );
    expect(manifestResp.status()).toBe(200);
    const manifestJson = (await manifestResp.json()) as {
      items: Array<{ order_id: string; delivery_status: string }>;
    };
    expect(manifestJson.items.some((m) => m.order_id === order.id && m.delivery_status === "PENDING")).toBe(
      true,
    );

    const dispatch1Resp = await adminApiRequest(
      request,
      "PATCH",
      `/api/v1/admin/deliveries/${order.id}/dispatch`,
      managerToken,
      { driver_name: "Liam O'Connor" },
    );
    expect(dispatch1Resp.status(), await dispatch1Resp.text()).toBe(200);

    await page.getByRole("button", { name: "Refresh Order" }).click();
    await expect(page.getByText("Out for Delivery", { exact: true }).first()).toBeVisible();
    await expect(page.getByText("Assigned driver: Liam O'Connor")).toBeVisible();

    const fail1Resp = await adminApiRequest(
      request,
      "PATCH",
      `/api/v1/admin/deliveries/${order.id}/complete`,
      managerToken,
      { outcome: "FAILED", reason: "No answer at front gate" },
    );
    expect(fail1Resp.status(), await fail1Resp.text()).toBe(200);

    await page.getByRole("button", { name: "Refresh Order" }).click();
    await expect(page.getByText("Delivery Failed", { exact: true }).first()).toBeVisible();
    await expect(page.getByText("Reason: No answer at front gate")).toBeVisible();

    const dispatch2Resp = await adminApiRequest(
      request,
      "PATCH",
      `/api/v1/admin/deliveries/${order.id}/dispatch`,
      managerToken,
      { driver_name: "Siobhan Doyle" },
    );
    expect(dispatch2Resp.status(), await dispatch2Resp.text()).toBe(200);

    const deliverResp = await adminApiRequest(
      request,
      "PATCH",
      `/api/v1/admin/deliveries/${order.id}/complete`,
      managerToken,
      { outcome: "DELIVERED", reason: "Handed to customer at porch" },
    );
    expect(deliverResp.status(), await deliverResp.text()).toBe(200);

    await page.getByRole("button", { name: "Refresh Order" }).click();
    await expect(page.getByText("Delivered", { exact: true }).first()).toBeVisible();
    await expect(page.getByText("Attempt #1 · Driver: Liam O'Connor")).toBeVisible();
    await expect(page.getByText("Attempt #2 · Driver: Siobhan Doyle")).toBeVisible();
    await expect(page.getByRole("heading", { name: "Order Timeline" })).toBeVisible();

    // 8. Execute outbox worker against Mock SES and verify all 7 customer emails were delivered cleanly
    const ses = await startMockSesServer();
    try {
      await runOutboxWorkerOnce(ses.endpointUrl);

      const finalDb = inspectCustomerDbState(authenticatedCustomer.email);
      const deliveredOrder = onlyItem(finalDb.orders, "delivered order");
      expect(deliveredOrder.status).toBe("DELIVERED");
      expect(finalDb.delivery_attempts).toHaveLength(2);
      expect(finalDb.delivery_attempts[0]?.outcome).toBe("FAILED");
      expect(finalDb.delivery_attempts[0]?.failure_reason).toBe("No answer at front gate");
      expect(finalDb.delivery_attempts[1]?.outcome).toBe("DELIVERED");

      expect(finalDb.outbox_jobs.length).toBe(7);
      for (const job of finalDb.outbox_jobs) {
        expect(job.status).toBe("SENT");
      }

      const customerEmails = ses.emails.filter((mail) =>
        mail.to.includes(authenticatedCustomer.email),
      );
      expect(customerEmails).toHaveLength(7);
      const subjects = customerEmails.map((m) => m.subject);
      expect(subjects).toContain(`Payment received & order ${order.order_number} confirmed`);
      expect(subjects).toContain(`Order ${order.order_number} has been packed`);
      expect(subjects).toContain(`Refund processed for order ${order.order_number}`);
      expect(subjects.filter((s) => s === `Order ${order.order_number} is out for delivery`)).toHaveLength(
        2,
      );
      expect(subjects).toContain(`Delivery attempt update for order ${order.order_number}`);
      expect(subjects).toContain(`Order ${order.order_number} delivered`);

      const packedEmail = customerEmails.find(
        (m) => m.subject === `Order ${order.order_number} has been packed`,
      );
      expect(packedEmail?.bodyText).toContain("EUR 15.75");
      const failedDeliveryEmail = customerEmails.find(
        (m) => m.subject === `Delivery attempt update for order ${order.order_number}`,
      );
      expect(failedDeliveryEmail?.bodyText).toContain("No answer at front gate");
    } finally {
      await ses.close();
    }
  });
});
