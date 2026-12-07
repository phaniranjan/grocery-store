import { expect, test } from "../fixtures/auth.fixture";
import {
  addProductFromCatalogue,
  addProductFromDetailPage,
  fillInlineCheckoutAddress,
  prepareCollectionCheckout,
  selectSlotAndCapturePreview,
  waitForAuthenticatedCatalogueLoad,
} from "../fixtures/checkout.fixture";
import { inspectCustomerDbState } from "../fixtures/db.fixture";
import {
  loginAdminPortalViaUi,
  SEED_MANAGER_CREDENTIALS,
  SEED_PICKER_CREDENTIALS,
} from "../fixtures/ops.fixture";
import { SEED_PRODUCTS } from "../fixtures/test-data";

test.describe("3G.6: Admin Orders & Fulfilment Operations (UI + BFF)", () => {
  test.setTimeout(90_000);
  test("executes picking, substitutions, delivery dispatch/completion, Click & Collect handover, and manager-only order cancellation & slot controls", async ({
    page,
    authenticatedCustomer,
  }) => {
    // 1. Customer places Delivery Order #1 (with ALLOW_SIMILAR item for substitution test)
    await waitForAuthenticatedCatalogueLoad(page, "/catalogue");
    await addProductFromCatalogue(page, SEED_PRODUCTS.eggs.name, 2);
    await addProductFromDetailPage(page, SEED_PRODUCTS.gingerBeer.name, {
      quantity: "3",
      substitutionPref: "ALLOW_SIMILAR",
    });

    await page.goto("/checkout");
    await expect(
      page.getByRole("heading", { name: "Delivery, Slot & Order Review" }),
    ).toBeVisible();
    await fillInlineCheckoutAddress(page);
    await selectSlotAndCapturePreview(page, "DELIVERY");
    await page.getByRole("button", { name: "Place Order & Pay" }).click();
    await page.getByRole("button", { name: "Complete Simulated Payment" }).click();
    await expect(page.getByRole("heading", { name: "Order Confirmed" })).toBeVisible();

    // 2. Customer places Click & Collect Order #2 and obtains their pickup code from customer UI
    await prepareCollectionCheckout(page, {
      productName: SEED_PRODUCTS.sourdough.name,
      quantity: 5,
    });
    await page.getByRole("button", { name: "Place Order & Pay" }).click();
    await page.getByRole("button", { name: "Complete Simulated Payment" }).click();
    await expect(page.getByRole("heading", { name: "Order Confirmed" })).toBeVisible();

    await page.getByRole("link", { name: "View Order Details" }).click();
    await expect(page).toHaveURL(/\/orders\/[0-9a-f-]+$/);
    const customerPickupCodeEl = page.locator(
      'xpath=//p[normalize-space(.)="Pickup Code"]/following-sibling::p[1]',
    );
    await expect(customerPickupCodeEl).toBeVisible();
    const customerPickupCode = (await customerPickupCodeEl.innerText()).trim();
    expect(customerPickupCode).toMatch(/^[A-Z0-9]{4,16}$/);

    // 3. Customer places Click & Collect Order #3 for Manager cancellation verification
    await prepareCollectionCheckout(page, {
      productName: SEED_PRODUCTS.milk.name,
      quantity: 9,
    });
    await page.getByRole("button", { name: "Place Order & Pay" }).click();
    await page.getByRole("button", { name: "Complete Simulated Payment" }).click();
    await expect(page.getByRole("heading", { name: "Order Confirmed" })).toBeVisible();

    const dbState = inspectCustomerDbState(authenticatedCustomer.email);
    const deliveryOrder = dbState.orders.find((o) => o.fulfilment_type === "DELIVERY");
    expect(deliveryOrder).toBeTruthy();
    const collectionOrders = dbState.orders.filter((o) => o.fulfilment_type === "COLLECTION");
    expect(collectionOrders).toHaveLength(2);
    const [collectOrder, cancelOrder] = collectionOrders;

    // 4. Sign into Admin Portal as PICKER_STAFF on /admin/orders
    await page.goto("/admin/orders");
    await loginAdminPortalViaUi(page, SEED_PICKER_CREDENTIALS);
    await expect(page).toHaveURL(/\/admin\/orders$/);
    await expect(page.getByRole("heading", { name: /orders & picking queue/i })).toBeVisible();

    // Search Delivery Order #1 by order_number
    await page.getByLabel(/search order number/i).fill(deliveryOrder!.order_number);
    await page.getByRole("button", { name: /^Filter$/i }).click();
    await expect(
      page.getByRole("heading", { name: `Order ${deliveryOrder!.order_number}` }),
    ).toBeVisible();

    // Verify Cancel Order is hidden for PICKER_STAFF and BFF enforces 403
    await expect(page.getByRole("button", { name: /^Cancel Order$/i })).toHaveCount(0);
    const pickerCancelStatus = await page.evaluate(async (orderId) => {
      const resp = await fetch(`/api/admin/orders/${orderId}/status`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ to_status: "CANCELLED", reason: "Unauthorized picker attempt" }),
      });
      return resp.status;
    }, deliveryOrder!.id);
    expect(pickerCancelStatus).toBe(403);

    // Start picking Delivery Order #1
    await page.getByRole("button", { name: /^Start Picking$/i }).click();
    await expect(page.getByRole("status")).toContainText(/moved to picking/i);

    // Pick Eggs in full
    const eggsRow = page.locator("tr", { hasText: SEED_PRODUCTS.eggs.name });
    await eggsRow.getByRole("button", { name: /^Pick Full$/i }).click();
    await expect(page.getByRole("status")).toContainText(/recorded picked quantity/i);

    // Substitute Ginger Beer (ALLOW_SIMILAR) with Sparkling Water
    const gingerRow = page.locator("tr", { hasText: SEED_PRODUCTS.gingerBeer.name });
    await gingerRow.getByRole("button", { name: /^Substitute$/i }).click();
    await gingerRow.getByLabel(/search in-stock substitute/i).fill("Sparkling Wicklow");
    await gingerRow.getByRole("button", { name: /^Search$/i }).click();
    await expect(gingerRow.getByLabel(/substitute product/i)).toContainText(
      SEED_PRODUCTS.water.name,
    );
    await gingerRow.getByRole("button", { name: /^Apply Substitute$/i }).click();
    await expect(page.getByRole("status")).toContainText(/applied substitute/i);
    await expect(gingerRow).toContainText(/Substituted with/i);

    // Mark Delivery Order #1 as PACKED
    await page.getByRole("button", { name: /^Mark Packed$/i }).click();
    await expect(page.getByRole("status")).toContainText(/moved to packed/i);

    // Search and pack Click & Collect Order #2 (pickup code is redacted from staff order detail)
    await page.getByLabel(/search order number/i).fill(collectOrder!.order_number);
    await page.getByRole("button", { name: /^Filter$/i }).click();
    await expect(
      page.getByRole("heading", { name: `Order ${collectOrder!.order_number}` }),
    ).toBeVisible();
    await expect(page.getByRole("main")).not.toContainText(customerPickupCode);

    await page.getByRole("button", { name: /^Start Picking$/i }).click();
    await expect(page.getByRole("status")).toContainText(/moved to picking/i);

    const sourdoughRow = page.locator("tr", { hasText: SEED_PRODUCTS.sourdough.name });
    await sourdoughRow.getByRole("button", { name: /^Pick Full$/i }).click();
    await expect(page.getByRole("status")).toContainText(/recorded picked quantity/i);

    await page.getByRole("button", { name: /^Mark Packed$/i }).click();
    await expect(page.getByRole("status")).toContainText(/moved to packed/i);

    // 5. Navigate to /admin/fulfilment as PICKER_STAFF
    await page.goto("/admin/fulfilment");
    await expect(page.getByRole("heading", { name: /fulfilment & dispatch/i })).toBeVisible();

    // Dispatch & Deliver Order #1
    const deliveryCard = page.getByTestId(`delivery-row-${deliveryOrder!.order_number}`);
    await expect(deliveryCard).toBeVisible();
    await deliveryCard.getByRole("button", { name: /^Dispatch Driver$/i }).click();
    await deliveryCard.getByLabel(/driver name/i).fill("Aoife Driver");
    await deliveryCard.getByRole("button", { name: /^Confirm Dispatch$/i }).click();
    await expect(page.getByRole("status")).toContainText(
      new RegExp(`Dispatched ${deliveryOrder!.order_number}`, "i"),
    );

    await deliveryCard.getByRole("button", { name: /^Mark Delivered$/i }).click();
    await expect(page.getByRole("status")).toContainText(
      new RegExp(`Marked ${deliveryOrder!.order_number} as Delivered`, "i"),
    );

    // Click & Collect tab: assert staff queue omits pickup_code while allowing customer-code search
    await page.getByRole("tab", { name: /click & collect/i }).click();
    const collectionCard = page.getByTestId(`collection-row-${collectOrder!.order_number}`);
    await expect(collectionCard).toBeVisible();
    await expect(collectionCard).not.toContainText(customerPickupCode);

    const queueCheck = await page.evaluate(async (code) => {
      const resp = await fetch(
        `/api/admin/fulfilment/collections?pickup_code=${encodeURIComponent(code)}`,
      );
      const json = (await resp.json()) as { items: Array<Record<string, unknown>> };
      return {
        status: resp.status,
        count: json.items.length,
        hasPickupCodeField: json.items.some((entry) =>
          Object.prototype.hasOwnProperty.call(entry, "pickup_code"),
        ),
        orderIds: json.items.map((entry) => entry.order_id),
      };
    }, customerPickupCode);
    expect(queueCheck.status).toBe(200);
    expect(queueCheck.count).toBe(1);
    expect(queueCheck.hasPickupCodeField).toBe(false);
    expect(queueCheck.orderIds).toContain(collectOrder!.id);

    await collectionCard.getByRole("button", { name: /^Mark Ready$/i }).click();
    await collectionCard.getByLabel(/staging zone/i).fill("Chilled-B2");
    await collectionCard.getByRole("button", { name: /^Confirm Ready$/i }).click();
    await expect(page.getByRole("status")).toContainText(/ready for pickup/i);

    // Search via customer-supplied pickup code in staff UI without exposing the code
    await page.getByLabel(/^Pickup Code$/i).fill(customerPickupCode);
    await page.getByRole("button", { name: /^Apply$/i }).click();
    await expect(collectionCard).toBeVisible();
    await expect(collectionCard).not.toContainText(customerPickupCode);

    // Reject wrong pickup code before accepting customer-provided code
    await collectionCard.getByRole("button", { name: /^Complete Handover$/i }).click();
    const verifyCodeInput = collectionCard.getByLabel(/verify customer pickup code/i);
    await verifyCodeInput.fill("WRNG99");
    await collectionCard.getByRole("button", { name: /^Verify & Handover$/i }).click();
    await expect(page.getByRole("alert")).toBeVisible();

    await verifyCodeInput.fill(customerPickupCode);
    await collectionCard.getByRole("button", { name: /^Verify & Handover$/i }).click();
    await expect(page.getByRole("status")).toContainText(
      new RegExp(`Handover completed for ${collectOrder!.order_number}`, "i"),
    );

    // Scheduled Slots tab is read-only for PICKER_STAFF
    await page.getByRole("tab", { name: /scheduled slots/i }).click();
    await expect(page.getByText(/read-only schedule/i)).toBeVisible();
    await expect(page.getByRole("button", { name: /^Generate Slots$/i })).toHaveCount(0);

    // 6. Sign in as STORE_MANAGER to verify Slot Controls + Order Cancellation
    await page.getByRole("banner").getByRole("button", { name: /sign out/i }).click();
    await expect(page).toHaveURL(/\/admin\/login\?reason=signed_out$/);
    await loginAdminPortalViaUi(page, SEED_MANAGER_CREDENTIALS);
    await expect(page).toHaveURL(/\/admin$/);
    await page.goto("/admin/fulfilment?tab=slots");
    await expect(page.getByRole("button", { name: /^Generate Slots$/i })).toBeVisible();

    // Block then immediately Unblock seed slot so later tests still have open capacity
    const firstSlotRow = page.locator("tbody tr").first();
    await firstSlotRow.getByRole("button", { name: /^Block$/i }).click();
    await expect(page.getByRole("status")).toContainText(/blocked slot/i);
    await firstSlotRow.getByRole("button", { name: /^Unblock$/i }).click();
    await expect(page.getByRole("status")).toContainText(/unblocked slot/i);

    // Cancel Order #3 via Manager UI on /admin/orders
    await page.goto(`/admin/orders?orderId=${cancelOrder!.id}`);
    await expect(
      page.getByRole("heading", { name: `Order ${cancelOrder!.order_number}` }),
    ).toBeVisible();
    await page.getByRole("button", { name: /^Cancel Order$/i }).click();
    await page.getByLabel(/cancellation reason/i).fill("Manager test cancellation");
    await page.getByRole("button", { name: /^Confirm Cancel$/i }).click();
    await expect(page.getByRole("status")).toContainText(/moved to cancelled/i);
    await expect(page.getByText(/Manager test cancellation/)).toBeVisible();
  });
});
