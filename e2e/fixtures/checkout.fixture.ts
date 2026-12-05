import { expect, type Page } from "@playwright/test";
import { DUBLIN_DELIVERY_ADDRESS } from "./test-data";

export async function addProductFromCatalogue(
  page: Page,
  productName: string,
  count = 1,
): Promise<void> {
  const card = page
    .locator("div")
    .filter({ has: page.getByRole("heading", { name: productName, exact: true }) })
    .filter({ has: page.getByRole("button", { name: /^Add\b/i }) })
    .last();

  for (let i = 0; i < count; i += 1) {
    const addBtn = card.getByRole("button", { name: /^Add\b/i });
    await expect(addBtn).toBeEnabled();
    await addBtn.click();
    await expect(card.getByText(`Added ${productName} to cart.`)).toBeVisible();
  }
}

export async function selectFirstAvailableSlot(
  page: Page,
  fulfilmentType: "DELIVERY" | "COLLECTION",
): Promise<void> {
  const groupLabel =
    fulfilmentType === "DELIVERY"
      ? "Available delivery slots"
      : "Available collection slots";
  const slotGroup = page.getByRole("radiogroup", { name: groupLabel });
  const firstSlot = slotGroup.locator('button[role="radio"]:not([disabled])').first();
  await expect(firstSlot).toBeVisible();
  await firstSlot.click();
  await expect(firstSlot).toHaveAttribute("aria-checked", "true");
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
