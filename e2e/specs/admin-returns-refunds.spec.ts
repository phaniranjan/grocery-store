import { expect, test } from "../fixtures/auth.fixture";
import {
  addProductFromCatalogue,
  fillInlineCheckoutAddress,
  selectSlotAndCapturePreview,
  waitForAuthenticatedCatalogueLoad,
} from "../fixtures/checkout.fixture";
import {
  inspectCustomerDbState,
  inspectInventoryDbState,
  inspectReturnsRefundsDbState,
  onlyItem,
} from "../fixtures/db.fixture";
import {
  adminApiRequest,
  loginAdminPortalViaUi,
  loginStoreManagerToken,
  SEED_MANAGER_CREDENTIALS,
  SEED_PICKER_CREDENTIALS,
} from "../fixtures/ops.fixture";
import { SEED_PRODUCTS } from "../fixtures/test-data";

test.describe("3G.7: Customer & Admin Refunds and Physical Returns (UI + BFF + PostgreSQL)", () => {
  test.setTimeout(90_000);

  test("handles standalone refund without restock, PICKER_STAFF 403 restriction, and inspected partial restock via RETURN_RESTOCK", async ({
    page,
    request,
    authenticatedCustomer,
  }) => {
    // 1. Customer places a Delivery order with 4x Sourdough Country Loaf (€16.80)
    await waitForAuthenticatedCatalogueLoad(page, "/catalogue");
    await addProductFromCatalogue(page, SEED_PRODUCTS.sourdough.name, 4);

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

    const dbState = inspectCustomerDbState(authenticatedCustomer.email);
    const order = onlyItem(dbState.orders, "delivery order");
    const orderItem = onlyItem(dbState.order_items, "sourdough order item");

    // 2. Move delivery order through PICKING -> PACKED -> OUT_FOR_DELIVERY -> DELIVERED
    const managerToken = await loginStoreManagerToken(request);

    const startPickResp = await adminApiRequest(
      request,
      "PATCH",
      `/api/v1/admin/orders/${order.id}/status`,
      managerToken,
      { to_status: "PICKING", reason: "Start E2E returns picking" },
    );
    expect(startPickResp.status(), await startPickResp.text()).toBe(200);

    const pickResp = await adminApiRequest(
      request,
      "POST",
      `/api/v1/admin/orders/${order.id}/items/${orderItem.id}/pick`,
      managerToken,
      { action: "PICKED", picked_qty: "4.000" },
    );
    expect(pickResp.status(), await pickResp.text()).toBe(200);

    const packResp = await adminApiRequest(
      request,
      "PATCH",
      `/api/v1/admin/orders/${order.id}/status`,
      managerToken,
      { to_status: "PACKED", reason: "Packed E2E delivery order" },
    );
    expect(packResp.status(), await packResp.text()).toBe(200);

    const dispatchResp = await adminApiRequest(
      request,
      "PATCH",
      `/api/v1/admin/deliveries/${order.id}/dispatch`,
      managerToken,
      { driver_name: "Aoife Driver" },
    );
    expect(dispatchResp.status(), await dispatchResp.text()).toBe(200);

    const deliverResp = await adminApiRequest(
      request,
      "PATCH",
      `/api/v1/admin/deliveries/${order.id}/complete`,
      managerToken,
      { outcome: "DELIVERED", reason: "Delivered to customer" },
    );
    expect(deliverResp.status(), await deliverResp.text()).toBe(200);

    const stockAfterDelivery = inspectInventoryDbState(SEED_PRODUCTS.sourdough.sku);

    // Refresh storefront order view and verify Refunds & Physical Returns panel is available
    await page.getByRole("button", { name: "Refresh Order" }).click();
    await expect(page.getByText("Delivered", { exact: true }).first()).toBeVisible();
    await expect(page.getByRole("heading", { name: /refunds & physical returns/i })).toBeVisible();

    // 3. Customer submits standalone refund request (no physical return)
    await page.getByRole("button", { name: /^Request Refund$/i }).click();
    await page.getByLabel("Requested refund (EUR)").fill("4.20");
    await page.getByLabel("Details").fill("Crushed crust on one loaf");
    await page.getByRole("button", { name: /^Submit Refund Request$/i }).click();
    await expect(page.getByText(/refund request rfr-/i)).toBeVisible();

    // 4. Customer submits separate physical return for 2 loaves
    await page.getByRole("button", { name: /^Request Return$/i }).click();
    await page.getByLabel("Quantity to return").fill("2");
    await page.getByLabel("Return reason").fill("Returning two unopened loaves");
    await page.getByRole("button", { name: /^Submit Return Request$/i }).click();
    await expect(page.getByText(/return request ret-/i)).toBeVisible();

    // 5. PICKER_STAFF must be denied on /admin/refunds and BFF admin return/refund routes
    await page.goto("/admin/refunds");
    await loginAdminPortalViaUi(page, SEED_PICKER_CREDENTIALS);
    await expect(page).toHaveURL(/\/admin\/refunds$/);
    await expect(page.getByRole("heading", { name: /access denied/i })).toBeVisible();
    await expect(page.getByRole("heading", { name: /refunds & returns/i })).toHaveCount(0);

    const pickerBffStatuses = await page.evaluate(async () => {
      const [reqResp, retResp] = await Promise.all([
        fetch("/api/admin/refund-requests"),
        fetch("/api/admin/returns"),
      ]);
      return { reqStatus: reqResp.status, retStatus: retResp.status };
    });
    expect(pickerBffStatuses.reqStatus).toBe(403);
    expect(pickerBffStatuses.retStatus).toBe(403);

    // Sign out picker and sign in as STORE_MANAGER
    await page.evaluate(async () => {
      await fetch("/api/auth/logout", { method: "POST" });
    });
    await page.goto("/admin/login?next=/admin/refunds");
    await loginAdminPortalViaUi(page, SEED_MANAGER_CREDENTIALS);
    await expect(page).toHaveURL(/\/admin\/refunds$/);
    await expect(page.getByRole("heading", { name: /refunds & returns/i })).toBeVisible();

    // 6. STORE_MANAGER filters and approves the standalone refund request
    await page.getByLabel(/search requests/i).fill(order.order_number);
    await page.getByRole("button", { name: /^Filter$/i }).click();
    await expect(
      page.getByRole("heading", { name: `Order ${order.order_number}` }),
    ).toBeVisible();

    await page.getByRole("button", { name: /approve & issue refund/i }).click();
    await expect(page.getByRole("status")).toContainText(/approved and refunded/i);

    const stockAfterStandaloneRefund = inspectInventoryDbState(SEED_PRODUCTS.sourdough.sku);
    expect(Number(stockAfterStandaloneRefund.on_hand_qty)).toBe(
      Number(stockAfterDelivery.on_hand_qty),
    );

    // 7. STORE_MANAGER switches to Physical Returns tab -> authorize -> receive 2 -> inspect 1 restockable + 1 damaged
    await page.getByRole("tab", { name: /physical returns/i }).click();
    await page.getByLabel(/search physical returns/i).fill(order.order_number);
    await page.getByRole("button", { name: /^Filter$/i }).click();
    await expect(
      page.getByRole("heading", { name: `Order ${order.order_number}` }),
    ).toBeVisible();

    await page.getByRole("button", { name: /^Authorize Return$/i }).click();
    await expect(page.getByRole("status")).toContainText(/authorized/i);

    await page.getByRole("button", { name: /^Record Physical Receipt$/i }).click();
    await expect(page.getByRole("status")).toContainText(/recorded physical receipt/i);

    const restockableInput = page.getByLabel("Restockable");
    const damagedInput = page.getByLabel("Damaged");
    await restockableInput.fill("1");
    await damagedInput.fill("1");
    await page.getByRole("button", { name: /inspect & restock/i }).click();
    await expect(page.getByRole("status")).toContainText(/inspected .* and restocked/i);

    // 8. Verify PostgreSQL state: +1.000 RETURN_RESTOCK only (not +2.000)
    const stockAfterInspection = inspectInventoryDbState(SEED_PRODUCTS.sourdough.sku);
    expect(Number(stockAfterInspection.on_hand_qty)).toBe(
      Number(stockAfterDelivery.on_hand_qty) + 1,
    );

    const returnsRefundsDb = inspectReturnsRefundsDbState(order.id);
    const refundReq = onlyItem(returnsRefundsDb.refund_requests, "refund_request");
    expect(refundReq.status).toBe("REFUNDED");
    expect(refundReq.requires_return).toBe(false);
    expect(refundReq.approved_amount).toBe("4.20");
    expect(refundReq.refund_id).toBeTruthy();

    const returnReq = onlyItem(returnsRefundsDb.return_requests, "return_request");
    expect(returnReq.status).toBe("INSPECTED");
    expect(returnReq.refund_request_id).toBeNull();
    expect(returnReq.received_at).toBeTruthy();
    expect(returnReq.inspected_at).toBeTruthy();

    const returnItem = onlyItem(returnsRefundsDb.return_items, "return_item");
    expect(returnItem.received_qty).toBe("2.000");
    expect(returnItem.restockable_qty).toBe("1.000");
    expect(returnItem.damaged_qty).toBe("1.000");
    expect(returnItem.disposed_qty).toBe("0.000");

    const restockMovement = onlyItem(
      returnsRefundsDb.return_inventory_movements,
      "RETURN_RESTOCK movement",
    );
    expect(restockMovement.reason).toBe("RETURN_RESTOCK");
    expect(restockMovement.delta_qty).toBe("1.000");
  });
});
