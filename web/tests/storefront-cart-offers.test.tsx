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
  useSearchParams: () => new URLSearchParams(),
}));

import { StorefrontCartProvider } from "@/components/storefront/cart-provider";
import { CartWorkspace } from "@/components/storefront/cart-workspace";
import type { CartResponse } from "@/lib/cart/types";

const CUSTOMER_ID = "88888888-8888-4888-8888-888888888888";
const PROFILE_ID = "77777777-7777-4777-8777-777777777777";
const PROD_ID = "44444444-4444-4444-8444-444444444444";

const BASE_CART: CartResponse = {
  id: "99999999-9999-4999-8999-999999999999",
  customer_id: CUSTOMER_ID,
  promo_code: null,
  promo_warning: null,
  promo_warning_code: null,
  items: [
    {
      id: PROD_ID,
      product_id: PROD_ID,
      sku: "IE-BAKE-001",
      name: "Sourdough Country Loaf 800g",
      slug: "sourdough-country-loaf",
      brand: "Bakers",
      image_url: null,
      pricing_unit: "UNIT",
      unit_display_label: "800g",
      quantity: "5.000",
      substitution_pref: "ALLOW_SIMILAR",
      is_active: true,
      available_qty: "20.000",
      in_stock: true,
      low_stock: false,
      unit_price_incl_vat: "4.20",
      deposit_amount_eur: "0.00",
      tax_category: {
        id: "66666666-6666-4666-8666-666666666666",
        code: "ZERO",
        name: "Zero VAT",
        rate: "0.0000",
      },
      unit_price_snapshot_eur: "4.20",
      deposit_snapshot_eur: "0.00",
      tax_rate_snapshot: "0.0000",
      price_changed: false,
      deposit_changed: false,
      tax_rate_changed: false,
      unit_price_delta_eur: "0.00",
      insufficient_stock: false,
      warnings: [],
      line_subtotal_incl_vat: "21.00",
      discount_allocated: "0.00",
      line_deposit_total: "0.00",
      line_vat_amount: "0.00",
      line_total_incl_vat: "21.00",
    },
  ],
  item_count: 1,
  availability_advisory: true,
  has_warnings: false,
  has_price_changes: false,
  has_stock_issues: false,
  subtotal_incl_vat: "21.00",
  discount_amount: "0.00",
  deposit_total: "0.00",
  vat_total: "0.00",
  vat_buckets: [],
  estimated_total_incl_vat: "21.00",
  tax_config_confirmed: true,
  updated_at: "2026-12-07T10:00:00Z",
};

describe("CartWorkspace active offers discovery", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("displays available active offers and lets signed-in customers apply one in a single click", async () => {
    const user = userEvent.setup();
    let currentCart = BASE_CART;

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";

      if (url.includes("/api/customer/auth/me")) {
        return new Response(
          JSON.stringify({
            authenticated: true,
            user: {
              id: CUSTOMER_ID,
              email: "aoife@example.ie",
              role: "CUSTOMER",
              is_active: true,
              email_verified_at: null,
              created_at: "2026-12-01T10:00:00Z",
            },
            profile: {
              id: PROFILE_ID,
              user_id: CUSTOMER_ID,
              email: "aoife@example.ie",
              first_name: "Aoife",
              last_name: "Byrne",
              phone: "+353871234567",
              default_substitution_pref: "ALLOW_SIMILAR",
              marketing_opt_in: false,
              anonymized_at: null,
              created_at: "2026-12-01T10:00:00Z",
              updated_at: "2026-12-01T10:00:00Z",
            },
          }),
          { status: 200 },
        );
      }
      if (url.endsWith("/api/cart") && method === "GET") {
        return new Response(JSON.stringify(currentCart), { status: 200 });
      }
      if (url.endsWith("/api/promotions/active") && method === "GET") {
        return new Response(
          JSON.stringify({
            items: [
              {
                id: "11111111-1111-4111-8111-111111111111",
                code: "WELCOME5",
                discount_type: "FIXED_AMOUNT",
                discount_value: "5.00",
                min_order_eur: "20.00",
                max_discount_eur: null,
                ends_at: "2026-12-31T23:59:00Z",
                max_uses_per_customer: 1,
                customer_redemptions_used: 0,
                remaining_uses_for_customer: 1,
                eligible_for_customer: true,
              },
              {
                id: "22222222-2222-4222-8222-222222222222",
                code: "USEDUP10",
                discount_type: "FIXED_AMOUNT",
                discount_value: "10.00",
                min_order_eur: "30.00",
                max_discount_eur: null,
                ends_at: "2026-12-31T23:59:00Z",
                max_uses_per_customer: 1,
                customer_redemptions_used: 1,
                remaining_uses_for_customer: 0,
                eligible_for_customer: false,
              },
            ],
            total: 2,
          }),
          { status: 200 },
        );
      }
      if (url.endsWith("/api/cart/promo") && method === "POST") {
        currentCart = {
          ...BASE_CART,
          promo_code: "WELCOME5",
          discount_amount: "5.00",
          estimated_total_incl_vat: "16.00",
        };
        return new Response(JSON.stringify(currentCart), { status: 200 });
      }
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCartProvider>
        <CartWorkspace />
      </StorefrontCartProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText(/available offers/i)).toBeInTheDocument();
    });
    expect(screen.getByText("WELCOME5")).toBeInTheDocument();
    expect(screen.getByText(/limit reached/i)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Use WELCOME5" }));

    await waitFor(() => {
      expect(screen.getByText("Applied")).toBeInTheDocument();
    });
    expect(screen.getByRole("button", { name: "In Cart" })).toBeDisabled();
  });
});
