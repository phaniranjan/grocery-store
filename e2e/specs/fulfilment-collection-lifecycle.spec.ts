import { expect, test } from "../fixtures/auth.fixture";
import { prepareCollectionCheckout } from "../fixtures/checkout.fixture";
import { inspectCustomerDbState, onlyItem } from "../fixtures/db.fixture";
import {
  adminApiRequest,
  loginStoreManagerToken,
  runOutboxWorkerOnce,
  startMockSesServer,
} from "../fixtures/ops.fixture";
import { SEED_PRODUCTS } from "../fixtures/test-data";

interface AdminOrderDetailDto {
  id: string;
  order_number: string;
  status: string;
  items: Array<{ id: string }>;
  collection_fulfilment: {
    pickup_code: string;
    staging_zone: string | null;
    status: string;
  } | null;
}

test.describe("3D.3: Fulfilment Lifecycle — Click & Collect Staging, Handover & Notifications", () => {
  test("picks, packs, stages READY_FOR_COLLECTION with pickup code verification, hands over, and sends collection emails", async ({
    page,
    request,
    authenticatedCustomer,
  }) => {
    // 1. Place and confirm a Click & Collect order
    await prepareCollectionCheckout(page, {
      productName: SEED_PRODUCTS.gingerBeer.name,
      quantity: 3,
    });
    await page.getByRole("button", { name: "Place Order & Pay" }).click();
    await page.getByRole("button", { name: "Complete Simulated Payment" }).click();
    await expect(page.getByRole("heading", { name: "Order Confirmed" })).toBeVisible();

    await page.getByRole("link", { name: "View Order Details" }).click();
    await expect(page).toHaveURL(/\/orders\/[0-9a-f-]+$/);
    await expect(page.getByText("Preparing Order", { exact: true })).toBeVisible();

    const dbState = inspectCustomerDbState(authenticatedCustomer.email);
    const order = onlyItem(dbState.orders, "collection order");
    const managerToken = await loginStoreManagerToken(request);

    // 2. Pick and pack order
    const pickStartResp = await adminApiRequest(
      request,
      "PATCH",
      `/api/v1/admin/orders/${order.id}/status`,
      managerToken,
      { to_status: "PICKING" },
    );
    expect(pickStartResp.status()).toBe(200);
    const pickingDetail = (await pickStartResp.json()) as AdminOrderDetailDto;
    const pickupCode = pickingDetail.collection_fulfilment?.pickup_code ?? "";
    expect(pickupCode).toMatch(/^[A-Z0-9]{6}$/);

    for (const item of pickingDetail.items) {
      const pickResp = await adminApiRequest(
        request,
        "POST",
        `/api/v1/admin/orders/${order.id}/items/${item.id}/pick`,
        managerToken,
        { action: "PICKED" },
      );
      expect(pickResp.status()).toBe(200);
    }

    const packResp = await adminApiRequest(
      request,
      "PATCH",
      `/api/v1/admin/orders/${order.id}/status`,
      managerToken,
      { to_status: "PACKED" },
    );
    expect(packResp.status()).toBe(200);

    // 3. Verify collection desk queue lists the STAGING order & blocks handover before READY
    const queueResp = await adminApiRequest(
      request,
      "GET",
      `/api/v1/admin/collections?pickup_code=${encodeURIComponent(pickupCode)}`,
      managerToken,
    );
    expect(queueResp.status()).toBe(200);
    const queueJson = (await queueResp.json()) as {
      items: Array<{ order_id: string; collection_status: string }>;
    };
    expect(
      queueJson.items.some((q) => q.order_id === order.id && q.collection_status === "STAGING"),
    ).toBe(true);

    const earlyCollectResp = await adminApiRequest(
      request,
      "POST",
      `/api/v1/admin/collections/${order.id}/collect`,
      managerToken,
      { pickup_code: pickupCode },
    );
    expect(earlyCollectResp.status()).toBe(409);

    // 4. Mark READY_FOR_COLLECTION in staging zone and verify customer UI updates
    const readyResp = await adminApiRequest(
      request,
      "PATCH",
      `/api/v1/admin/collections/${order.id}/ready`,
      managerToken,
      { staging_zone: "Chilled Locker B2", note: "Staged in chiller locker" },
    );
    expect(readyResp.status(), await readyResp.text()).toBe(200);

    await page.getByRole("button", { name: "Refresh Order" }).click();
    await expect(page.getByText("Ready for Collection", { exact: true }).first()).toBeVisible();
    await expect(page.getByText("Ready for Pickup", { exact: true })).toBeVisible();
    await expect(page.getByText("Staging zone: Chilled Locker B2")).toBeVisible();
    await expect(page.getByText(pickupCode, { exact: true })).toBeVisible();

    // 5. Reject invalid pickup code, then complete handover with valid pickup code
    const wrongCodeResp = await adminApiRequest(
      request,
      "POST",
      `/api/v1/admin/collections/${order.id}/collect`,
      managerToken,
      { pickup_code: "WRNG99" },
    );
    expect(wrongCodeResp.status()).toBe(422);

    const collectResp = await adminApiRequest(
      request,
      "POST",
      `/api/v1/admin/collections/${order.id}/collect`,
      managerToken,
      { pickup_code: pickupCode, note: "Verified customer ID at desk" },
    );
    expect(collectResp.status(), await collectResp.text()).toBe(200);

    await page.getByRole("button", { name: "Refresh Order" }).click();
    await expect(page.getByText("Collected", { exact: true }).first()).toBeVisible();
    await expect(page.getByText(/Collected at:/)).toBeVisible();

    // 6. Flush outbox worker via Mock SES and verify READY & COLLECTED emails
    const ses = await startMockSesServer();
    try {
      await runOutboxWorkerOnce(ses.endpointUrl);

      const finalDb = inspectCustomerDbState(authenticatedCustomer.email);
      const collectedOrder = onlyItem(finalDb.orders, "collected order");
      expect(collectedOrder.status).toBe("COLLECTED");
      expect(finalDb.refunds).toHaveLength(0);
      expect(finalDb.outbox_jobs).toHaveLength(4);
      for (const job of finalDb.outbox_jobs) {
        expect(job.status).toBe("SENT");
      }

      const customerEmails = ses.emails.filter((mail) =>
        mail.to.includes(authenticatedCustomer.email),
      );
      expect(customerEmails).toHaveLength(4);
      const subjects = customerEmails.map((m) => m.subject);
      expect(subjects).toContain(`Payment received & order ${order.order_number} confirmed`);
      expect(subjects).toContain(`Order ${order.order_number} has been packed`);
      expect(subjects).toContain(`Order ${order.order_number} is ready for collection`);
      expect(subjects).toContain(`Order ${order.order_number} collected`);

      const readyEmail = customerEmails.find(
        (m) => m.subject === `Order ${order.order_number} is ready for collection`,
      );
      expect(readyEmail?.bodyText).toContain("Chilled Locker B2");
      expect(readyEmail?.bodyText).toContain(pickupCode);
    } finally {
      await ses.close();
    }
  });
});
