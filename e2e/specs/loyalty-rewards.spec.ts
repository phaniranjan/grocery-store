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
  SEED_MANAGER_CREDENTIALS,
  SEED_PICKER_CREDENTIALS,
} from "../fixtures/ops.fixture";
import { SEED_PRODUCTS } from "../fixtures/test-data";

test.describe("3G.9: Customer Loyalty & Rewards Lifecycle (UI + BFF + PostgreSQL)", () => {
  test.setTimeout(120_000);

  test("enforces PICKER_STAFF 403, manager configures & adjusts points, customer redeems at checkout, and earns points only when COLLECTED", async ({
    page,
    request,
    authenticatedCustomer,
  }) => {
    // 1. PICKER_STAFF must be denied access to /admin/loyalty and BFF endpoints
    await page.goto("/admin/loyalty");
    await loginAdminPortalViaUi(page, SEED_PICKER_CREDENTIALS);
    await expect(page).toHaveURL(/\/admin\/loyalty$/);
    await expect(page.getByRole("heading", { name: /access denied/i })).toBeVisible();
    await expect(page.getByRole("heading", { name: /customer loyalty & rewards/i })).toHaveCount(0);

    const pickerStatuses = await page.evaluate(async () => {
      const [cfgResp, custResp] = await Promise.all([
        fetch("/api/admin/loyalty/config"),
        fetch("/api/admin/loyalty/customers"),
      ]);
      return { cfgStatus: cfgResp.status, custStatus: custResp.status };
    });
    expect(pickerStatuses.cfgStatus).toBe(403);
    expect(pickerStatuses.custStatus).toBe(403);

    // 2. STORE_MANAGER signs in, verifies/saves rules, and issues 200 bonus points
    await page.evaluate(async () => {
      await fetch("/api/auth/logout", { method: "POST" });
    });
    await page.goto("/admin/login?next=/admin/loyalty");
    await loginAdminPortalViaUi(page, SEED_MANAGER_CREDENTIALS);
    await expect(page).toHaveURL(/\/admin\/loyalty$/);
    await expect(page.getByRole("heading", { name: /customer loyalty & rewards/i })).toBeVisible();

    await expect(page.getByRole("button", { name: /save loyalty rules/i })).toBeEnabled();
    await page.getByLabel(/earn rate/i).fill("1.00");
    await page.getByLabel(/redeem rate/i).fill("100");
    await page.getByLabel(/min redeem points/i).fill("100");
    await page.getByLabel(/max merchandise % off/i).fill("50");
    await page.getByRole("button", { name: /save loyalty rules/i }).click();
    await expect(page.getByRole("status")).toContainText(/updated loyalty rules successfully/i);

    await page.getByLabel(/search customer wallets/i).fill(authenticatedCustomer.email);
    await page.getByRole("button", { name: /^Search$/i }).click();
    const custButton = page.getByRole("button", { name: new RegExp(authenticatedCustomer.email, "i") });
    await expect(custButton).toBeVisible();
    await custButton.click();

    await page.getByLabel(/points \(\+\/-\)/i).fill("200");
    await page.getByLabel(/audit reason/i).fill("E2E loyalty welcome credit");
    await page.getByRole("button", { name: /apply adjustment/i }).click();
    await expect(page.getByRole("status")).toContainText(/applied adjustment/i);

    // 3. Customer checks /account wallet and ledger
    await page.goto("/account");
    await expect(page.getByRole("heading", { name: /loyalty & rewards wallet/i })).toBeVisible();
    await expect(page.getByText("E2E loyalty welcome credit")).toBeVisible();
    await expect(page.getByText(/200 pts/i).first()).toBeVisible();

    // 4. Customer shops Ginger Beer (4 * EUR 6.40 = EUR 25.60 merch + DRS), chooses Store Collection,
    // redeems 200 pts (-EUR 2.00) at checkout, and completes payment.
    await waitForAuthenticatedCatalogueLoad(page, "/catalogue");
    await addProductFromCatalogue(page, SEED_PRODUCTS.gingerBeer.name, 4);

    await page.goto("/checkout");
    await expect(page.getByRole("heading", { name: /1\. Fulfilment Method/i })).toBeVisible();
    await page.getByRole("radio", { name: /store collection/i }).click();
    await selectSlotAndCapturePreview(page, "COLLECTION");

    const redeemInput = page.getByLabel(/redeem loyalty points/i);
    await expect(redeemInput).toBeVisible();
    await redeemInput.fill("200");
    const redeemPreviewPromise = page.waitForResponse(
      (resp) =>
        resp.url().includes("/api/checkout/preview") &&
        resp.request().method() === "POST" &&
        resp.status() === 200,
    );
    await page.getByRole("button", { name: /apply points/i }).click();
    await redeemPreviewPromise;

    await expect(page.getByText(/loyalty points discount \(200 pts\)/i)).toBeVisible();
    await expect(page.getByText("-€2.00")).toBeVisible();
    // 25.60 - 2.00 = 23.60 eligible merch (DRS excluded) -> +23 pts
    await expect(page.getByText("+23 pts")).toBeVisible();

    await page.getByRole("button", { name: "Place Order & Pay" }).click();
    await page.getByRole("button", { name: "Complete Simulated Payment" }).click();
    await expect(page.getByRole("heading", { name: "Order Confirmed" })).toBeVisible();

    const dbStateAfterConfirm = inspectCustomerDbState(authenticatedCustomer.email);
    const order = onlyItem(dbStateAfterConfirm.orders, "loyalty collection order");
    const orderItems = dbStateAfterConfirm.order_items;
    expect(orderItems.length).toBeGreaterThan(0);

    // 5. Before COLLECTED: balance is 0 pts (redeemed 200, NOT earned yet)
    await page.goto("/account");
    await expect(page.getByText(/Redeemed 200 points/i)).toBeVisible();
    await expect(page.getByText(/^0 pts$/i).first()).toBeVisible();

    // 6. Store Manager picks, packs, stages, and completes Store Collection handover -> COLLECTED
    const mgrToken = await loginStoreManagerToken(request);
    expect(
      (
        await adminApiRequest(request, "PATCH", `/api/v1/admin/orders/${order.id}/status`, mgrToken, {
          to_status: "PICKING",
          reason: "E2E picking",
        })
      ).status(),
    ).toBe(200);

    for (const item of orderItems) {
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
          reason: "E2E packed",
        })
      ).status(),
    ).toBe(200);

    const detailResp = await adminApiRequest(
      request,
      "GET",
      `/api/v1/admin/orders/${order.id}`,
      mgrToken,
    );
    expect(detailResp.status()).toBe(200);
    const orderDetail = (await detailResp.json()) as {
      collection_fulfilment?: { pickup_code?: string };
    };
    const pickupCode = orderDetail.collection_fulfilment?.pickup_code;
    expect(pickupCode).toBeTruthy();

    expect(
      (
        await adminApiRequest(
          request,
          "PATCH",
          `/api/v1/admin/collections/${order.id}/ready`,
          mgrToken,
          { staging_zone: "Ambient 1" },
        )
      ).status(),
    ).toBe(200);

    expect(
      (
        await adminApiRequest(
          request,
          "POST",
          `/api/v1/admin/collections/${order.id}/collect`,
          mgrToken,
          { pickup_code: pickupCode },
        )
      ).status(),
    ).toBe(200);

    // 7. Customer verifies earned 23 pts in /account wallet & ledger
    await page.reload();
    await expect(page.getByText(new RegExp(`Earned 23 points on completed order ${order.order_number}`, "i"))).toBeVisible();
    await expect(page.getByText(/Eligible: €23\.60/i)).toBeVisible();
    await expect(page.getByText(/23 pts/i).first()).toBeVisible();
  });
});
