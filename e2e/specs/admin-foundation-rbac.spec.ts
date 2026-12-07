import { registerCustomerViaBff, test, expect } from "../fixtures/auth.fixture";
import {
  loginAdminPortalViaUi,
  SEED_ADMIN_CREDENTIALS,
  SEED_MANAGER_CREDENTIALS,
  SEED_PICKER_CREDENTIALS,
} from "../fixtures/ops.fixture";
import { SEED_PRODUCTS } from "../fixtures/test-data";

test.describe("Admin portal foundation and RBAC", () => {
  test("redirects unauthenticated traffic with ?next= and sanitizes unsafe redirect targets", async ({
    page,
  }) => {
    await page.goto("/admin/orders");
    await expect(page).toHaveURL(/\/admin\/login\?next=%2Fadmin%2Forders$/);

    await loginAdminPortalViaUi(page, SEED_PICKER_CREDENTIALS);
    await expect(page).toHaveURL(/\/admin\/orders$/);
    await expect(page.getByRole("heading", { name: /orders & picking queue/i })).toBeVisible();

    await page.getByRole("banner").getByRole("button", { name: /sign out/i }).click();
    await expect(page).toHaveURL(/\/admin\/login\?reason=signed_out$/);

    await page.goto("/admin/login?next=https://evil.example/phish");
    await loginAdminPortalViaUi(page, SEED_MANAGER_CREDENTIALS);
    await expect(page).toHaveURL(/\/admin$/);
    await expect(
      page.getByRole("heading", { name: /grocery store operations portal/i }),
    ).toBeVisible();
  });

  test("denies CUSTOMER accounts on /admin/login and keeps staff and customer sessions isolated", async ({
    page,
    customerCredentials,
  }) => {
    await registerCustomerViaBff(page, customerCredentials);
    await page.goto("/account");
    await expect(page.getByText(customerCredentials.email)).toBeVisible();

    await page.goto("/admin/login");
    await loginAdminPortalViaUi(page, {
      email: customerCredentials.email,
      password: customerCredentials.password,
    });
    await expect(page).toHaveURL(/\/admin\/login/);
    await expect(page.locator("form").getByRole("alert")).toContainText(
      /staff role|operations portal/i,
    );

    await loginAdminPortalViaUi(page, SEED_ADMIN_CREDENTIALS);
    await expect(page).toHaveURL(/\/admin$/);
    await expect(page.getByRole("banner")).toContainText("System Admin");

    // Storefront customer session remains untouched while signed into Admin Portal
    await page.goto("/account");
    await expect(page.getByText(customerCredentials.email)).toBeVisible();

    // Admin session remains untouched when returning to /admin/staff
    await page.goto("/admin/staff");
    await expect(page.getByRole("heading", { name: /staff management/i })).toBeVisible();
  });

  test("enforces PICKER_STAFF role navigation, read-only inventory (UI + BFF), and denied routes", async ({
    page,
  }) => {
    await page.goto("/admin/login");
    await loginAdminPortalViaUi(page, SEED_PICKER_CREDENTIALS);
    await expect(page).toHaveURL(/\/admin$/);

    const nav = page.getByRole("navigation", { name: /operations navigation/i });
    await expect(nav.getByRole("link", { name: /dashboard/i })).toBeVisible();
    await expect(nav.getByRole("link", { name: /orders/i })).toBeVisible();
    await expect(nav.getByRole("link", { name: /inventory/i })).toBeVisible();
    await expect(nav.getByRole("link", { name: /fulfilment/i })).toBeVisible();

    await expect(nav.getByRole("link", { name: /catalogue/i })).toHaveCount(0);
    await expect(nav.getByRole("link", { name: /promotions/i })).toHaveCount(0);
    await expect(nav.getByRole("link", { name: /refunds/i })).toHaveCount(0);
    await expect(nav.getByRole("link", { name: /reports/i })).toHaveCount(0);
    await expect(nav.getByRole("link", { name: /staff management/i })).toHaveCount(0);
    await expect(nav.getByRole("link", { name: /settings/i })).toHaveCount(0);

    await nav.getByRole("link", { name: /inventory/i }).click();
    await expect(page).toHaveURL(/\/admin\/inventory$/);
    await expect(
      page.getByRole("heading", { name: /inventory availability \(read-only\)/i }),
    ).toBeVisible();
    await expect(page.getByText(/read-only view:/i)).toBeVisible();
    await expect(page.getByText(SEED_PRODUCTS.milk.name)).toBeVisible();
    await expect(page.getByRole("button", { name: /^adjust$/i })).toHaveCount(0);
    await expect(page.getByRole("button", { name: /^history$/i })).toHaveCount(0);
    await expect(page.getByRole("button", { name: /bulk csv stock-take/i })).toHaveCount(0);

    // Verify BFF rejects all manager-only inventory endpoints with 403 without revoking valid staff cookie
    const pickerBffStatuses = await page.evaluate(async () => {
      const adjustResp = await fetch(
        "/api/admin/inventory/11111111-1111-1111-1111-111111111111/adjust",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ reason: "RESTOCK", delta_qty: "1" }),
        },
      );
      const movementsResp = await fetch(
        "/api/admin/inventory/11111111-1111-1111-1111-111111111111/movements",
      );
      const form = new FormData();
      form.append(
        "file",
        new Blob(["sku,counted_qty\nIE-DAIRY-001,10\n"], { type: "text/csv" }),
        "stock.csv",
      );
      const bulkResp = await fetch("/api/admin/inventory/bulk-import", {
        method: "POST",
        body: form,
      });
      return {
        adjust: adjustResp.status,
        movements: movementsResp.status,
        bulk: bulkResp.status,
      };
    });
    expect(pickerBffStatuses).toEqual({ adjust: 403, movements: 403, bulk: 403 });

    // Direct URL access to every manager-only and admin-only route shows Access Denied inside intact shell
    for (const deniedPath of [
      "/admin/catalogue",
      "/admin/purchasing",
      "/admin/promotions",
      "/admin/refunds",
      "/admin/reports",
      "/admin/staff",
      "/admin/settings",
    ]) {
      await page.goto(deniedPath);
      await expect(page.getByRole("heading", { name: /access denied/i })).toBeVisible();
      await expect(page.getByRole("navigation", { name: /operations navigation/i })).toBeVisible();
    }

    await page.getByRole("banner").getByRole("button", { name: /sign out/i }).click();
    await expect(page).toHaveURL(/\/admin\/login\?reason=signed_out$/);

    await page.goto("/admin");
    await expect(page).toHaveURL(/\/admin\/login$/);
  });

  test("distinguishes STORE_MANAGER and ADMIN permissions across inventory, staff, and settings", async ({
    page,
  }) => {
    await page.goto("/admin/login");
    await loginAdminPortalViaUi(page, SEED_MANAGER_CREDENTIALS);
    await expect(page).toHaveURL(/\/admin$/);

    const nav = page.getByRole("navigation", { name: /operations navigation/i });
    await expect(nav.getByRole("link", { name: /catalogue/i })).toBeVisible();
    await expect(nav.getByRole("link", { name: /purchasing/i })).toBeVisible();
    await expect(nav.getByRole("link", { name: /promotions/i })).toBeVisible();
    await expect(nav.getByRole("link", { name: /refunds/i })).toBeVisible();
    await expect(nav.getByRole("link", { name: /reports/i })).toBeVisible();
    await expect(nav.getByRole("link", { name: /staff management/i })).toHaveCount(0);
    await expect(nav.getByRole("link", { name: /settings/i })).toHaveCount(0);

    await nav.getByRole("link", { name: /inventory/i }).click();
    await expect(page).toHaveURL(/\/admin\/inventory$/);
    await expect(page.getByRole("button", { name: /bulk csv stock-take/i })).toBeVisible();
    await expect(page.getByRole("button", { name: /^adjust$/i }).first()).toBeVisible();

    for (const deniedAdminPath of ["/admin/staff", "/admin/settings"]) {
      await page.goto(deniedAdminPath);
      await expect(page.getByRole("heading", { name: /access denied/i })).toBeVisible();
      await expect(page.getByRole("main")).toContainText(/System Admin/i);
    }

    await page.getByRole("banner").getByRole("button", { name: /sign out/i }).click();
    await expect(page).toHaveURL(/\/admin\/login\?reason=signed_out$/);

    await loginAdminPortalViaUi(page, SEED_ADMIN_CREDENTIALS);
    await expect(page).toHaveURL(/\/admin$/);

    const adminNav = page.getByRole("navigation", { name: /operations navigation/i });
    await expect(adminNav.getByRole("link", { name: /staff management/i })).toBeVisible();
    await expect(adminNav.getByRole("link", { name: /settings/i })).toBeVisible();

    await adminNav.getByRole("link", { name: /settings/i }).click();
    await expect(page).toHaveURL(/\/admin\/settings$/);
    await expect(page.getByRole("heading", { name: /store settings/i })).toBeVisible();
  });
});
