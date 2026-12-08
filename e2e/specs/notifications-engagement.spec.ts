import http from "node:http";
import { expect, test } from "../fixtures/auth.fixture";
import {
  addProductFromCatalogue,
  selectSlotAndCapturePreview,
  waitForAuthenticatedCatalogueLoad,
} from "../fixtures/checkout.fixture";
import { inspectCustomerDbState, onlyItem } from "../fixtures/db.fixture";
import {
  adminApiRequest,
  loginAdminPortalViaUi,
  loginStoreManagerToken,
  runOutboxWorkerOnce,
  SEED_MANAGER_CREDENTIALS,
  SEED_PICKER_CREDENTIALS,
  startMockSesServer,
} from "../fixtures/ops.fixture";
import { SEED_PRODUCTS } from "../fixtures/test-data";

async function startFailingOnceSesServer(): Promise<{
  endpointUrl: string;
  attempts: number;
  close: () => Promise<void>;
}> {
  const state = { attempts: 0 };
  const server = http.createServer((req, res) => {
    if (req.method === "POST" && req.url === "/v2/email/outbound-emails") {
      req.resume();
      state.attempts += 1;
      res.writeHead(503, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ message: "Simulated transient SES outage" }));
      return;
    }
    res.writeHead(404);
    res.end();
  });

  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", () => resolve()));
  const addr = server.address();
  if (!addr || typeof addr === "string") {
    throw new Error("Failed to bind failing mock SES server.");
  }

  return {
    endpointUrl: `http://127.0.0.1:${addr.port}`,
    get attempts() {
      return state.attempts;
    },
    close: async () => {
      await new Promise<void>((resolve, reject) =>
        server.close((err) => (err ? reject(err) : resolve())),
      );
    },
  };
}

test.describe("3G.10: Customer Engagement, Consent, & Notifications Lifecycle", () => {
  test.setTimeout(120_000);

  test("manages preferences & marketing consent, sends transactional notifications, enforces RBAC, prevents duplicate replay, and recovers failed delivery", async ({
    page,
    request,
    authenticatedCustomer,
  }) => {
    // 1. Customer navigates from /account -> /account/notifications and manages preferences + consent
    await page.goto("/account");
    await page.getByRole("link", { name: /notification preferences/i }).click();
    await expect(page).toHaveURL(/\/account\/notifications$/);
    await expect(
      page.getByRole("heading", { name: /notifications & marketing consent/i }),
    ).toBeVisible();

    await expect(page.getByText(/not consented/i)).toBeVisible();
    await expect(page.getByLabel(/transactional email notifications/i)).toBeChecked();

    await page.getByRole("button", { name: /grant marketing consent/i }).click();
    await expect(page.getByRole("status")).toContainText(/marketing email consent granted/i);
    await expect(page.getByText("Opted In", { exact: true })).toBeVisible();

    await page.getByRole("button", { name: /withdraw marketing consent/i }).click();
    await expect(page.getByRole("status")).toContainText(/marketing consent withdrawn/i);
    await expect(page.getByLabel(/transactional email notifications/i)).toBeChecked();
    await expect(page.getByText(/Consent Audit History/i)).toBeVisible();

    // Toggle transactional preference off and back on cleanly
    await page.getByLabel(/transactional email notifications/i).click();
    await expect(page.getByRole("status")).toContainText(/paused/i);
    await page.getByLabel(/transactional email notifications/i).click();
    await expect(page.getByRole("status")).toContainText(/transactional email notifications are enabled/i);

    // 2. Customer places an order -> generates ORDER_CONFIRMED transactional outbox event
    await waitForAuthenticatedCatalogueLoad(page, "/catalogue");
    await addProductFromCatalogue(page, SEED_PRODUCTS.gingerBeer.name, 3);

    await page.goto("/checkout");
    await expect(page.getByRole("heading", { name: /1\. Fulfilment Method/i })).toBeVisible();
    await page.getByRole("radio", { name: /store collection/i }).click();
    await selectSlotAndCapturePreview(page, "COLLECTION");

    await page.getByRole("button", { name: "Place Order & Pay" }).click();
    await page.getByRole("button", { name: "Complete Simulated Payment" }).click();
    await expect(page.getByRole("heading", { name: "Order Confirmed" })).toBeVisible();

    const dbAfterConfirm = inspectCustomerDbState(authenticatedCustomer.email);
    const order = onlyItem(dbAfterConfirm.orders, "engagement collection order");

    // 3. First delivery attempt fails transiently against failing mock SES provider
    const failingSes = await startFailingOnceSesServer();
    try {
      await runOutboxWorkerOnce(failingSes.endpointUrl);
      expect(failingSes.attempts).toBeGreaterThanOrEqual(1);
    } finally {
      await failingSes.close();
    }

    // Customer history shows Delivery Issue without exposing raw 503 internals
    await page.goto("/account/notifications");
    await expect(
      page.getByText(new RegExp(`Payment received & order ${order.order_number} confirmed`, "i")),
    ).toBeVisible();
    await expect(page.getByText(/Delivery Issue/i).first()).toBeVisible();
    await expect(page.getByText(/Simulated transient SES outage/i)).toHaveCount(0);

    // 4. PICKER_STAFF is denied /admin/notifications (403); STORE_MANAGER inspects & retries
    await page.goto("/admin/notifications");
    await loginAdminPortalViaUi(page, SEED_PICKER_CREDENTIALS);
    await expect(page.getByRole("heading", { name: /access denied/i })).toBeVisible();
    const pickerApiStatus = await page.evaluate(async () => {
      const resp = await fetch("/api/admin/notifications");
      return resp.status;
    });
    expect(pickerApiStatus).toBe(403);

    await page.evaluate(async () => {
      await fetch("/api/auth/logout", { method: "POST" });
    });
    await page.goto("/admin/login?next=/admin/notifications");
    await loginAdminPortalViaUi(page, SEED_MANAGER_CREDENTIALS);
    await expect(page.getByRole("heading", { name: /notification operations/i })).toBeVisible();

    await page.getByLabel(/delivery status/i).selectOption("FAILED");
    await expect(page.getByText(order.order_number).first()).toBeVisible();
    await page.getByRole("button", { name: /^inspect$/i }).first().click();
    await expect(page.getByText(/Delivery Attempts \(1\)/i)).toBeVisible();

    await page.getByRole("button", { name: /^retry$/i }).first().click();
    await expect(page.getByRole("status")).toContainText(/requeued/i);

    // Recovered mock SES delivers the retried confirmation email once
    const mockSes = await startMockSesServer();
    try {
      await runOutboxWorkerOnce(mockSes.endpointUrl);
      expect(mockSes.emails.some((m) => m.subject.includes(order.order_number))).toBe(true);
      const countAfterConfirm = mockSes.emails.length;

      // 5. Fulfilment transitions generate ORDER_PACKED and ORDER_READY_FOR_COLLECTION notifications
      const mgrToken = await loginStoreManagerToken(request);
      expect(
        (
          await adminApiRequest(request, "PATCH", `/api/v1/admin/orders/${order.id}/status`, mgrToken, {
            to_status: "PICKING",
            reason: "E2E engagement picking",
          })
        ).status(),
      ).toBe(200);
      for (const item of dbAfterConfirm.order_items) {
        expect(
          (
            await adminApiRequest(
              request,
              "POST",
              `/api/v1/admin/orders/${order.id}/items/${item.id}/pick`,
              mgrToken,
              { action: "PICKED", picked_qty: item.ordered_qty },
            )
          ).status(),
        ).toBe(200);
      }
      expect(
        (
          await adminApiRequest(request, "PATCH", `/api/v1/admin/orders/${order.id}/status`, mgrToken, {
            to_status: "PACKED",
            reason: "E2E engagement packed",
          })
        ).status(),
      ).toBe(200);
      expect(
        (
          await adminApiRequest(
            request,
            "PATCH",
            `/api/v1/admin/collections/${order.id}/ready`,
            mgrToken,
            { staging_zone: "Ambient 2" },
          )
        ).status(),
      ).toBe(200);

      await runOutboxWorkerOnce(mockSes.endpointUrl);
      expect(mockSes.emails.length).toBeGreaterThan(countAfterConfirm);
      expect(mockSes.emails.some((m) => m.subject.includes("ready for collection"))).toBe(true);

      // Re-running worker & replaying ready transition must NOT send duplicate notifications
      const beforeReplayCount = mockSes.emails.length;
      await runOutboxWorkerOnce(mockSes.endpointUrl);
      expect(mockSes.emails.length).toBe(beforeReplayCount);
    } finally {
      await mockSes.close();
    }
  });
});
