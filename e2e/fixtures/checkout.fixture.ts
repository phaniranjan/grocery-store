import { expect, type Page } from "@playwright/test";
import { DUBLIN_DELIVERY_ADDRESS } from "./test-data";

export async function addProductFromCatalogue(
  page: Page,
  productName: string,
  count = 1,
): Promise<void> {
  // Anchor from the semantic product heading to its nearest ancestor card container.
  const heading = page.getByRole("heading", { name: productName, exact: true });
  const card = heading.locator(
    "xpath=ancestor::div[.//button[starts-with(normalize-space(.), 'Add')]][1]",
  );

  for (let i = 0; i < count; i += 1) {
    const addBtn = card.getByRole("button", { name: /^Add\b/i });
    await expect(addBtn).toBeEnabled();
    await addBtn.click();
    await expect(card.getByText(`Added ${productName} to cart.`)).toBeVisible();
  }
}

export async function waitForAuthenticatedCatalogueLoad(
  page: Page,
  urlPath = "/catalogue",
): Promise<void> {
  const initialCartReady = page.waitForResponse(
    (resp) =>
      resp.url().includes("/api/cart") &&
      resp.request().method() === "GET" &&
      resp.status() === 200,
  );
  await page.goto(urlPath);
  await initialCartReady;
}

export async function addProductFromDetailPage(
  page: Page,
  productName: string,
  options: {
    quantity: string;
    substitutionPref?: "ALLOW_SIMILAR" | "REFUND";
  },
): Promise<void> {
  await waitForAuthenticatedCatalogueLoad(page, "/catalogue");
  await page.getByRole("link", { name: productName, exact: true }).click();
  await expect(page).toHaveURL(/\/products\/[0-9a-f-]+$/);
  await expect(page.getByRole("heading", { name: productName, exact: true })).toBeVisible();

  const qtyInput = page.getByLabel(/^Quantity \(/);
  await qtyInput.fill(options.quantity);

  if (options.substitutionPref) {
    await page
      .getByLabel("If unavailable during picking")
      .selectOption(options.substitutionPref);
  }

  const addBtn = page.getByRole("button", { name: "Add to Cart" });
  await expect(addBtn).toBeEnabled();
  await addBtn.click();
  await expect(page.getByText(`Added ${productName} to cart.`)).toBeVisible();
}

export async function selectFirstAvailableSlot(
  page: Page,
  fulfilmentType: "DELIVERY" | "COLLECTION",
): Promise<void> {
  await selectSlotAndCapturePreview(page, fulfilmentType, 0);
}

export async function selectSlotAndCapturePreview(
  page: Page,
  fulfilmentType: "DELIVERY" | "COLLECTION",
  slotIndex = 0,
): Promise<{ slotId: string; totalAmount: string }> {
  const groupLabel =
    fulfilmentType === "DELIVERY"
      ? "Available delivery slots"
      : "Available collection slots";
  const slotGroup = page.getByRole("radiogroup", { name: groupLabel });
  const targetSlot = slotGroup.locator('button[role="radio"]:not([disabled])').nth(slotIndex);
  await expect(targetSlot).toBeVisible();

  const previewPromise = page.waitForResponse(
    (resp) =>
      resp.url().includes("/api/checkout/preview") &&
      resp.request().method() === "POST" &&
      resp.status() === 200,
  );
  await targetSlot.click();
  await expect(targetSlot).toHaveAttribute("aria-checked", "true");

  const previewResp = await previewPromise;
  const previewJson = (await previewResp.json()) as {
    slot_id: string;
    total_amount: string;
  };
  await expect(page.getByText("Live Quote", { exact: true })).toBeVisible();
  return {
    slotId: previewJson.slot_id,
    totalAmount: previewJson.total_amount,
  };
}

export async function prepareCollectionCheckout(
  page: Page,
  options: {
    productName: string;
    quantity: number;
    promoCode?: string;
    slotIndex?: number;
  },
): Promise<{ slotId: string; totalAmount: string }> {
  // Wait for StorefrontCartProvider initial auth + cart hydration before clicking Add.
  await waitForAuthenticatedCatalogueLoad(page, "/catalogue");
  await addProductFromCatalogue(page, options.productName, options.quantity);

  if (options.promoCode) {
    await page.goto("/cart");
    await page.getByLabel("Promo code").fill(options.promoCode);
    await page.getByRole("button", { name: "Apply" }).click();
    await expect(page.getByText(options.promoCode, { exact: true })).toBeVisible();
    await expect(page.getByText("Applied", { exact: true })).toBeVisible();
    await page.getByRole("link", { name: "Proceed to Checkout" }).click();
  } else {
    await page.goto("/checkout");
  }

  await expect(page).toHaveURL(/\/checkout/);
  await expect(
    page.getByRole("heading", { name: "Delivery, Slot & Order Review" }),
  ).toBeVisible();
  await page.getByRole("radio", { name: /Store Collection/i }).click();
  return selectSlotAndCapturePreview(page, "COLLECTION", options.slotIndex ?? 0);
}

export async function fillInlineCheckoutAddress(
  page: Page,
  address: typeof DUBLIN_DELIVERY_ADDRESS = DUBLIN_DELIVERY_ADDRESS,
): Promise<void> {
  await page.getByLabel("Address label").fill(address.label);
  await page.getByLabel("Eircode").fill(address.eircode);
  await page.getByLabel("Address line 1").fill(address.line_1);
  await page.getByLabel("Address line 2 (optional)").fill(address.line_2);
  await page.getByLabel("City").fill(address.city);
  await page.getByLabel("County").fill(address.county);
  await page.getByLabel("Delivery instructions (optional)").fill(address.delivery_notes);
  await page.getByRole("button", { name: "Use This Address" }).click();
  await expect(page.getByText(`Delivery available for ${address.eircode}`)).toBeVisible();
}
