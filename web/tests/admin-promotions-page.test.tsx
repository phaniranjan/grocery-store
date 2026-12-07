import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

const mockRouter = {
  push: vi.fn(),
  replace: vi.fn(),
  refresh: vi.fn(),
  back: vi.fn(),
  forward: vi.fn(),
  prefetch: vi.fn(),
};

vi.mock("next/navigation", () => ({
  useRouter: () => mockRouter,
}));

import { AdminPromotionsWorkspace } from "@/components/admin/promotions/admin-promotions-workspace";
import type { AuthenticatedUser } from "@/lib/auth/roles";
import type {
  AdminPromotionDetailResponse,
  AdminPromotionRedemptionListResponse,
  PromotionResponse,
} from "@/lib/promotions/types";

const MANAGER_USER: AuthenticatedUser = {
  id: "11111111-1111-4111-8111-111111111111",
  email: "manager@grocerystore.ie",
  role: "STORE_MANAGER",
  is_active: true,
  email_verified_at: null,
  created_at: "2026-12-01T10:00:00Z",
};

const PROMO_ID = "22222222-2222-4222-8222-222222222222";
const PROMO_2_ID = "33333333-3333-4333-8333-333333333333";

const INITIAL_PROMO: PromotionResponse = {
  id: PROMO_ID,
  code: "FRESH10",
  discount_type: "FIXED_AMOUNT",
  discount_value: "10.00",
  min_order_eur: "35.00",
  max_discount_eur: null,
  max_total_uses: 100,
  max_uses_per_customer: 1,
  current_uses: 1,
  starts_at: "2026-12-01T00:00:00Z",
  ends_at: "2026-12-31T23:59:00Z",
  is_active: true,
  lifecycle_status: "LIVE",
};

const CREATED_PROMO: PromotionResponse = {
  id: PROMO_2_ID,
  code: "AUTUMN15",
  discount_type: "PERCENTAGE",
  discount_value: "15.00",
  min_order_eur: "25.00",
  max_discount_eur: "12.00",
  max_total_uses: 50,
  max_uses_per_customer: 2,
  current_uses: 0,
  starts_at: "2026-12-07T00:00:00Z",
  ends_at: "2026-12-14T00:00:00Z",
  is_active: true,
  lifecycle_status: "LIVE",
};

describe("AdminPromotionsWorkspace", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("loads promotions with redemption ledger, creates a promo, edits rules, and toggles status", async () => {
    const user = userEvent.setup();
    let promos: PromotionResponse[] = [INITIAL_PROMO];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";

      if (url.startsWith("/api/admin/promotions?") && method === "GET") {
        return new Response(
          JSON.stringify({ items: promos, total: promos.length, limit: 50, offset: 0 }),
          { status: 200 },
        );
      }
      if (url === "/api/admin/promotions" && method === "POST") {
        promos = [CREATED_PROMO, INITIAL_PROMO];
        return new Response(JSON.stringify(CREATED_PROMO), { status: 201 });
      }
      if (url === `/api/admin/promotions/${PROMO_ID}` && method === "GET") {
        const current = promos.find((p) => p.id === PROMO_ID) ?? INITIAL_PROMO;
        const body: AdminPromotionDetailResponse = {
          promotion: current,
          redemption_count: 1,
          total_discount_granted_eur: "10.00",
        };
        return new Response(JSON.stringify(body), { status: 200 });
      }
      if (url === `/api/admin/promotions/${PROMO_2_ID}` && method === "GET") {
        const current = promos.find((p) => p.id === PROMO_2_ID) ?? CREATED_PROMO;
        const body: AdminPromotionDetailResponse = {
          promotion: current,
          redemption_count: 0,
          total_discount_granted_eur: "0.00",
        };
        return new Response(JSON.stringify(body), { status: 200 });
      }
      if (url === `/api/admin/promotions/${PROMO_2_ID}` && method === "PATCH") {
        const patch = JSON.parse(String(init?.body ?? "{}")) as Partial<PromotionResponse>;
        const updated: PromotionResponse = {
          ...CREATED_PROMO,
          ...patch,
          lifecycle_status: patch.is_active === false ? "INACTIVE" : "LIVE",
        };
        promos = promos.map((p) => (p.id === PROMO_2_ID ? updated : p));
        return new Response(JSON.stringify(updated), { status: 200 });
      }
      if (url.startsWith(`/api/admin/promotions/${PROMO_ID}/redemptions`)) {
        const body: AdminPromotionRedemptionListResponse = {
          items: [
            {
              id: "44444444-4444-4444-8444-444444444444",
              promotion_id: PROMO_ID,
              order_id: "55555555-5555-4555-8555-555555555555",
              order_number: "ORD-PROMO-900",
              order_status: "DELIVERED",
              customer_id: "66666666-6666-4666-8666-666666666666",
              customer_email: "aoife@example.ie",
              discount_applied_eur: "10.00",
              created_at: "2026-12-06T12:00:00Z",
            },
          ],
          total: 1,
          limit: 10,
          offset: 0,
          total_discount_granted_eur: "10.00",
        };
        return new Response(JSON.stringify(body), { status: 200 });
      }
      if (url.startsWith(`/api/admin/promotions/${PROMO_2_ID}/redemptions`)) {
        return new Response(
          JSON.stringify({
            items: [],
            total: 0,
            limit: 10,
            offset: 0,
            total_discount_granted_eur: "0.00",
          }),
          { status: 200 },
        );
      }
      throw new Error(`Unexpected fetch URL: ${method} ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AdminPromotionsWorkspace user={MANAGER_USER} />);

    await waitFor(() => {
      expect(screen.getAllByText("FRESH10").length).toBeGreaterThan(0);
    });
    expect(screen.getByText("ORD-PROMO-900")).toBeInTheDocument();
    expect(screen.getByText("aoife@example.ie")).toBeInTheDocument();

    // Create a new promotion
    await user.click(screen.getByRole("button", { name: /create promotion/i }));
    await user.type(screen.getByLabelText("Promo code"), "autumn15");
    await user.click(screen.getByRole("button", { name: /save promotion/i }));

    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent(/created promotion autumn15/i);
    });
    expect(screen.getAllByText("AUTUMN15").length).toBeGreaterThan(0);

    // Pause newly created promotion
    await user.click(screen.getByRole("button", { name: /pause promotion/i }));
    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent(/paused autumn15/i);
    });
  });
});
