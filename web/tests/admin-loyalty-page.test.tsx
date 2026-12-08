import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import AdminLoyaltyPage from "@/app/(admin)/admin/loyalty/page";
import { AdminLoyaltyWorkspace } from "@/components/admin/loyalty/admin-loyalty-workspace";
import type { UserRole } from "@/lib/auth/roles";

const getAdminSessionUserMock = vi.fn();

vi.mock("next/navigation", () => ({
  redirect: vi.fn(),
  usePathname: () => "/admin/loyalty",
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

const CUST_ID = "11111111-1111-4111-8111-111111111111";

describe("AdminLoyaltyPage and AdminLoyaltyWorkspace", () => {
  beforeEach(() => {
    getAdminSessionUserMock.mockReset();
    vi.restoreAllMocks();
  });

  it("denies PICKER_STAFF on /admin/loyalty", async () => {
    getAdminSessionUserMock.mockResolvedValueOnce({
      status: "forbidden",
      reason: "insufficient_role",
      user: {
        id: "p1",
        email: "picker@grocerystore.ie",
        role: "PICKER_STAFF",
        is_active: true,
        email_verified_at: null,
        created_at: "2026-12-08T10:00:00Z",
      },
    });

    const ui = await AdminLoyaltyPage();
    render(ui);
    expect(screen.getByRole("heading", { name: /access denied/i })).toBeInTheDocument();
  });

  it("loads loyalty config and customer wallet, updates rules, and applies audited adjustments", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";

      if (url === "/api/admin/loyalty/config" && method === "GET") {
        return new Response(
          JSON.stringify({
            is_enabled: true,
            earn_points_per_eur: "1.00",
            redeem_points_per_eur: 100,
            min_redeem_points: 100,
            max_redeem_pct_of_merchandise: 50,
            updated_at: "2026-12-08T10:00:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url === "/api/admin/loyalty/config" && method === "PATCH") {
        return new Response(
          JSON.stringify({
            is_enabled: true,
            earn_points_per_eur: "2.00",
            redeem_points_per_eur: 100,
            min_redeem_points: 100,
            max_redeem_pct_of_merchandise: 50,
            updated_at: "2026-12-08T10:05:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.startsWith("/api/admin/loyalty/customers?") && method === "GET") {
        return new Response(
          JSON.stringify({
            items: [
              {
                customer_id: CUST_ID,
                email: "ciara@grocerystore.ie",
                first_name: "Ciara",
                last_name: "Murphy",
                points_balance: 300,
                redeemable_points: 300,
                lifetime_points_earned: 300,
                lifetime_points_redeemed: 0,
              },
            ],
            total: 1,
            limit: 25,
            offset: 0,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.startsWith(`/api/admin/loyalty/customers/${CUST_ID}?`) && method === "GET") {
        return new Response(
          JSON.stringify({
            customer: {
              customer_id: CUST_ID,
              email: "ciara@grocerystore.ie",
              first_name: "Ciara",
              last_name: "Murphy",
              points_balance: 300,
              redeemable_points: 300,
              lifetime_points_earned: 300,
              lifetime_points_redeemed: 0,
            },
            transactions: [
              {
                id: "txn-1",
                transaction_type: "EARN",
                points_delta: 300,
                balance_after: 300,
                qualifying_amount_eur: "300.00",
                reason: "Earned 300 points on completed order ORD-1",
                created_at: "2026-12-08T09:00:00Z",
              },
            ],
            total_transactions: 1,
            limit: 20,
            offset: 0,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url === `/api/admin/loyalty/customers/${CUST_ID}/adjustments` && method === "POST") {
        return new Response(
          JSON.stringify({
            id: "txn-2",
            transaction_type: "ADMIN_ADJUSTMENT",
            points_delta: 150,
            balance_after: 450,
            reason: "Goodwill credit",
            created_at: "2026-12-08T10:10:00Z",
          }),
          { status: 201, headers: { "Content-Type": "application/json" } },
        );
      }
      throw new Error(`Unhandled fetch ${method} ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AdminLoyaltyWorkspace />);

    await waitFor(() =>
      expect(screen.getByRole("button", { name: /save loyalty rules/i })).toBeEnabled(),
    );
    expect(screen.getByRole("heading", { name: /ciara murphy/i })).toBeInTheDocument();
    expect(screen.getByText(/earned 300 points on completed order ord-1/i)).toBeInTheDocument();

    const earnInput = screen.getByLabelText(/earn rate/i);
    await user.clear(earnInput);
    await user.type(earnInput, "2.00");
    await user.click(screen.getByRole("button", { name: /save loyalty rules/i }));

    await waitFor(() =>
      expect(screen.getByRole("status")).toHaveTextContent(/updated loyalty rules successfully/i),
    );

    await user.clear(screen.getByLabelText(/points \(\+\/-\)/i));
    await user.type(screen.getByLabelText(/points \(\+\/-\)/i), "150");
    await user.type(screen.getByLabelText(/audit reason/i), "Goodwill credit");
    await user.click(screen.getByRole("button", { name: /apply adjustment/i }));

    await waitFor(() =>
      expect(screen.getByRole("status")).toHaveTextContent(/applied adjustment to ciara murphy/i),
    );
  });
});
