import { render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import AdminHomePage from "@/app/(admin)/admin/page";
import AdminCataloguePage from "@/app/(admin)/admin/catalogue/page";
import AdminFulfilmentPage from "@/app/(admin)/admin/fulfilment/page";
import AdminOrdersPage from "@/app/(admin)/admin/orders/page";
import AdminPromotionsPage from "@/app/(admin)/admin/promotions/page";
import AdminPurchasingPage from "@/app/(admin)/admin/purchasing/page";
import AdminRefundsPage from "@/app/(admin)/admin/refunds/page";
import AdminReportsPage from "@/app/(admin)/admin/reports/page";
import AdminSettingsPage from "@/app/(admin)/admin/settings/page";
import AdminStaffPage from "@/app/(admin)/admin/staff/page";
import type { AuthenticatedUser, UserRole } from "@/lib/auth/roles";

const redirectMock = vi.fn((target: string) => {
  throw new Error(`NEXT_REDIRECT:${target}`);
});
const getAdminSessionUserMock = vi.fn();
let currentPathname = "/admin";

vi.mock("next/navigation", () => ({
  redirect: (target: string) => redirectMock(target),
  usePathname: () => currentPathname,
  useRouter: () => ({
    push: vi.fn(),
    replace: vi.fn(),
    refresh: vi.fn(),
  }),
}));

vi.mock("@/lib/auth/server-session", () => ({
  getAdminSessionUser: (options?: { allowedRoles?: ReadonlySet<UserRole> }) =>
    getAdminSessionUserMock(options),
}));

function makeUser(role: UserRole, email: string): AuthenticatedUser {
  return {
    id: "44444444-4444-4444-4444-444444444444",
    email,
    role,
    is_active: true,
    email_verified_at: null,
    created_at: "2026-12-03T10:00:00Z",
  };
}

describe("Admin portal RBAC, navigation, and protected pages", () => {
  beforeEach(() => {
    currentPathname = "/admin";
    redirectMock.mockClear();
    getAdminSessionUserMock.mockReset();
  });

  it("redirects unauthenticated visitors to /admin/login with next for protected subpages", async () => {
    getAdminSessionUserMock.mockResolvedValueOnce({ status: "unauthenticated" });
    await expect(AdminHomePage()).rejects.toThrow("NEXT_REDIRECT:/admin/login");

    getAdminSessionUserMock.mockResolvedValueOnce({ status: "unauthenticated" });
    await expect(AdminStaffPage()).rejects.toThrow(
      "NEXT_REDIRECT:/admin/login?next=%2Fadmin%2Fstaff",
    );
  });

  it("renders access denied when authenticated user is not staff", async () => {
    getAdminSessionUserMock.mockResolvedValueOnce({
      status: "forbidden",
      reason: "not_staff",
      user: makeUser("CUSTOMER", "shopper@grocerystore.ie"),
    });

    const ui = await AdminHomePage();
    render(ui);

    expect(screen.getByRole("heading", { name: /access denied/i })).toBeInTheDocument();
    expect(screen.getByText(/Picker Staff, Store Manager, or System Admin/i)).toBeInTheDocument();
  });

  it("renders role-filtered sidebar navigation for PICKER_STAFF, STORE_MANAGER, and ADMIN", async () => {
    getAdminSessionUserMock.mockResolvedValueOnce({
      status: "authenticated",
      user: makeUser("PICKER_STAFF", "picker@grocerystore.ie"),
    });
    const pickerUi = await AdminHomePage();
    const { unmount } = render(pickerUi);

    const pickerNav = screen.getByRole("navigation", { name: /operations navigation/i });
    expect(within(pickerNav).getByRole("link", { name: /dashboard/i })).toHaveAttribute("href", "/admin");
    expect(within(pickerNav).getByRole("link", { name: /orders/i })).toHaveAttribute("href", "/admin/orders");
    expect(within(pickerNav).getByRole("link", { name: /inventory/i })).toHaveAttribute("href", "/admin/inventory");
    expect(within(pickerNav).getByRole("link", { name: /fulfilment/i })).toHaveAttribute("href", "/admin/fulfilment");
    expect(within(pickerNav).queryByRole("link", { name: /catalogue/i })).not.toBeInTheDocument();
    expect(within(pickerNav).queryByRole("link", { name: /purchasing/i })).not.toBeInTheDocument();
    expect(within(pickerNav).queryByRole("link", { name: /promotions/i })).not.toBeInTheDocument();
    expect(within(pickerNav).queryByRole("link", { name: /notifications/i })).not.toBeInTheDocument();
    expect(within(pickerNav).queryByRole("link", { name: /refunds/i })).not.toBeInTheDocument();
    expect(within(pickerNav).queryByRole("link", { name: /reports/i })).not.toBeInTheDocument();
    expect(within(pickerNav).queryByRole("link", { name: /staff management/i })).not.toBeInTheDocument();
    expect(within(pickerNav).queryByRole("link", { name: /settings/i })).not.toBeInTheDocument();
    expect(within(screen.getByRole("banner")).getByText("Picker Staff")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /sign out/i })).toBeInTheDocument();
    unmount();

    getAdminSessionUserMock.mockResolvedValueOnce({
      status: "authenticated",
      user: makeUser("STORE_MANAGER", "manager@grocerystore.ie"),
    });
    const managerUi = await AdminHomePage();
    const managerRendered = render(managerUi);
    const managerNav = screen.getByRole("navigation", { name: /operations navigation/i });
    expect(within(managerNav).getByRole("link", { name: /catalogue/i })).toHaveAttribute("href", "/admin/catalogue");
    expect(within(managerNav).getByRole("link", { name: /purchasing/i })).toHaveAttribute("href", "/admin/purchasing");
    expect(within(managerNav).getByRole("link", { name: /promotions/i })).toHaveAttribute("href", "/admin/promotions");
    expect(within(managerNav).getByRole("link", { name: /notifications/i })).toHaveAttribute("href", "/admin/notifications");
    expect(within(managerNav).getByRole("link", { name: /refunds/i })).toHaveAttribute("href", "/admin/refunds");
    expect(within(managerNav).getByRole("link", { name: /reports/i })).toHaveAttribute("href", "/admin/reports");
    expect(within(managerNav).queryByRole("link", { name: /staff management/i })).not.toBeInTheDocument();
    expect(within(managerNav).queryByRole("link", { name: /settings/i })).not.toBeInTheDocument();
    managerRendered.unmount();

    getAdminSessionUserMock.mockResolvedValueOnce({
      status: "authenticated",
      user: makeUser("ADMIN", "admin@grocerystore.ie"),
    });
    const adminUi = await AdminHomePage();
    render(adminUi);
    const adminNav = screen.getByRole("navigation", { name: /operations navigation/i });
    expect(within(adminNav).getByRole("link", { name: /staff management/i })).toHaveAttribute("href", "/admin/staff");
    expect(within(adminNav).getByRole("link", { name: /settings/i })).toHaveAttribute("href", "/admin/settings");
    expect(within(screen.getByRole("banner")).getByText("admin@grocerystore.ie")).toBeInTheDocument();
    expect(within(screen.getByRole("banner")).getByText("System Admin")).toBeInTheDocument();
  });

  it("enforces role guards across direct protected route pages", async () => {
    const picker = makeUser("PICKER_STAFF", "picker@grocerystore.ie");
    const manager = makeUser("STORE_MANAGER", "manager@grocerystore.ie");
    const admin = makeUser("ADMIN", "admin@grocerystore.ie");

    // Orders & Fulfilment allow PICKER_STAFF
    currentPathname = "/admin/orders";
    getAdminSessionUserMock.mockResolvedValueOnce({ status: "authenticated", user: picker });
    const ordersUi = await AdminOrdersPage();
    const r1 = render(ordersUi);
    expect(getAdminSessionUserMock.mock.calls[0]?.[0]?.allowedRoles?.has("PICKER_STAFF")).toBe(true);
    expect(screen.getByRole("heading", { name: /orders & picking queue/i })).toBeInTheDocument();
    r1.unmount();

    currentPathname = "/admin/fulfilment";
    getAdminSessionUserMock.mockResolvedValueOnce({ status: "authenticated", user: picker });
    const fulfilmentUi = await AdminFulfilmentPage();
    const r2 = render(fulfilmentUi);
    expect(screen.getByRole("heading", { name: /fulfilment & dispatch/i })).toBeInTheDocument();
    r2.unmount();

    // Catalogue, Promotions, Refunds, Reports deny PICKER_STAFF and allow STORE_MANAGER
    const managerRoutes = [
      { path: "/admin/catalogue", Page: AdminCataloguePage, heading: /catalogue management/i },
      { path: "/admin/purchasing", Page: AdminPurchasingPage, heading: /purchasing & receiving/i },
      { path: "/admin/promotions", Page: AdminPromotionsPage, heading: /promotions & vouchers/i },
      { path: "/admin/refunds", Page: AdminRefundsPage, heading: /refunds & returns/i },
      { path: "/admin/reports", Page: AdminReportsPage, heading: /operational reports/i },
    ];

    for (const route of managerRoutes) {
      currentPathname = route.path;
      getAdminSessionUserMock.mockResolvedValueOnce({
        status: "forbidden",
        reason: "insufficient_role",
        user: picker,
      });
      const deniedUi = await route.Page();
      const d = render(deniedUi);
      expect(screen.getByRole("heading", { name: /access denied/i })).toBeInTheDocument();
      // Staff portal shell remains intact so picker can navigate back to permitted areas
      expect(screen.getByRole("navigation", { name: /operations navigation/i })).toBeInTheDocument();
      d.unmount();

      getAdminSessionUserMock.mockResolvedValueOnce({
        status: "authenticated",
        user: manager,
      });
      const allowedUi = await route.Page();
      const a = render(allowedUi);
      expect(screen.getByRole("heading", { name: route.heading })).toBeInTheDocument();
      a.unmount();
    }

    // Staff Management & Settings deny PICKER_STAFF and STORE_MANAGER, and allow ADMIN
    for (const adminRoute of [
      { path: "/admin/staff", Page: AdminStaffPage, heading: /staff management/i },
      { path: "/admin/settings", Page: AdminSettingsPage, heading: /store settings/i },
    ]) {
      currentPathname = adminRoute.path;
      for (const deniedStaff of [picker, manager]) {
        getAdminSessionUserMock.mockResolvedValueOnce({
          status: "forbidden",
          reason: "insufficient_role",
          user: deniedStaff,
        });
        const deniedUi = await adminRoute.Page();
        const d = render(deniedUi);
        const passedRoles = getAdminSessionUserMock.mock.calls.at(-1)?.[0]?.allowedRoles;
        expect(passedRoles?.has("ADMIN")).toBe(true);
        expect(passedRoles?.has("STORE_MANAGER")).toBe(false);
        expect(passedRoles?.has("PICKER_STAFF")).toBe(false);
        expect(screen.getByRole("heading", { name: /access denied/i })).toBeInTheDocument();
        expect(within(screen.getByRole("main")).getByText(/System Admin/i)).toBeInTheDocument();
        d.unmount();
      }

      getAdminSessionUserMock.mockResolvedValueOnce({
        status: "authenticated",
        user: admin,
      });
      const allowedUi = await adminRoute.Page();
      const a = render(allowedUi);
      expect(screen.getByRole("heading", { name: adminRoute.heading })).toBeInTheDocument();
      a.unmount();
    }
  });

  it("renders session recovery component when access token expired during valid refresh window", async () => {
    getAdminSessionUserMock.mockResolvedValueOnce({ status: "needs_refresh" });
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(JSON.stringify({ user: { role: "ADMIN" } }), { status: 200 }),
    );

    const ui = await AdminHomePage();
    render(ui);

    expect(screen.getByText(/refreshing your admin session/i)).toBeInTheDocument();
  });
});
