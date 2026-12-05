import { test as base, expect, type Page } from "@playwright/test";
import { buildUniqueCustomer, type CustomerCredentials } from "./test-data";

export interface AuthFixtures {
  customerCredentials: CustomerCredentials;
  authenticatedCustomer: CustomerCredentials;
}

export async function registerCustomerViaBff(
  page: Page,
  customer: CustomerCredentials,
): Promise<void> {
  await page.goto("/account");
  const result = await page.evaluate(async (payload) => {
    const response = await fetch("/api/customer/auth/register", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const text = await response.text();
    return { status: response.status, text };
  }, {
    email: customer.email,
    password: customer.password,
    first_name: customer.firstName,
    last_name: customer.lastName,
    phone: customer.phone,
    default_substitution_pref: "ALLOW_SIMILAR",
    marketing_opt_in: false,
  });
  expect(result.status, result.text).toBe(201);
}

export const test = base.extend<AuthFixtures>({
  customerCredentials: async ({}, provide) => {
    await provide(buildUniqueCustomer());
  },

  authenticatedCustomer: async ({ page, customerCredentials }, provide) => {
    await registerCustomerViaBff(page, customerCredentials);
    await provide(customerCredentials);
  },
});

export { expect };
