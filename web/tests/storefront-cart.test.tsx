import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

const mockRouter = {
  push: vi.fn(),
  replace: vi.fn(),
  refresh: vi.fn(),
  back: vi.fn(),
  forward: vi.fn(),
  prefetch: vi.fn(),
};
const mockSearchParams = new URLSearchParams("next=/cart");

vi.mock("next/navigation", () => ({
  useRouter: () => mockRouter,
  useSearchParams: () => mockSearchParams,
}));

import { SiteHeader } from "@/components/layout/site-header";
import { AddToCartControl } from "@/components/storefront/add-to-cart-control";
import { StorefrontCartProvider } from "@/components/storefront/cart-provider";
import { CartWorkspace } from "@/components/storefront/cart-workspace";
import { CustomerAuthCard } from "@/components/storefront/customer-auth-card";
import {
  GUEST_CART_STORAGE_KEY,
  clearGuestCartEntries,
  hydrateGuestCartFromProducts,
  validateCartQuantityInput,
  writeGuestCartEntries,
} from "@/lib/cart/guest-cart";
import type { CartMergeResponse, CartResponse } from "@/lib/cart/types";
import type { StorefrontProduct } from "@/lib/catalogue/types";

const APPLES_ID = "33333333-3333-4333-8333-333333333333";
const WATER_ID = "44444444-4444-4444-8444-444444444444";

const APPLES_PRODUCT: StorefrontProduct = {
  id: APPLES_ID,
  sku: "FRT-APL-001",
  name: "Irish Honeycrisp Apples",
  slug: "irish-honeycrisp-apples",
  description: "Crisp orchard apples.",
  brand: "Orchard Vale",
  category_id: "11111111-1111-4111-8111-111111111111",
  pricing_unit: "KG",
  unit_display_label: "1 kg",
  estimated_weight_grams: 1000,
  unit_price_incl_vat: "2.40",
  compare_at_price: null,
  tax_category_id: "55555555-5555-4555-8555-555555555555",
  tax_category: {
    id: "55555555-5555-4555-8555-555555555555",
    code: "ZERO_0",
    name: "Zero-rated Food",
    rate: "0.0000",
  },
  deposit_amount_eur: "0.00",
  image_url: null,
  dietary_tags: ["vegan"],
  allergens: [],
  barcode: "5390001000012",
  is_age_restricted: false,
  is_active: true,
  available_qty: "5.000",
  in_stock: true,
  low_stock: false,
  created_at: "2026-01-10T10:00:00Z",
  updated_at: "2026-01-12T10:00:00Z",
};

const WATER_PRODUCT: StorefrontProduct = {
  id: WATER_ID,
  sku: "DRK-SPK-002",
  name: "Sparkling Ballygowan Water",
  slug: "sparkling-ballygowan-water",
  description: "Sparkling spring water.",
  brand: "Ballygowan",
  category_id: "11111111-1111-4111-8111-111111111111",
  pricing_unit: "UNIT",
  unit_display_label: "500 ml bottle",
  estimated_weight_grams: 520,
  unit_price_incl_vat: "1.23",
  compare_at_price: null,
  tax_category_id: "66666666-6666-4666-8666-666666666666",
  tax_category: {
    id: "66666666-6666-4666-8666-666666666666",
    code: "STANDARD_23",
    name: "Standard VAT",
    rate: "0.2300",
  },
  deposit_amount_eur: "0.15",
  image_url: null,
  dietary_tags: [],
  allergens: [],
  barcode: "5390001000099",
  is_age_restricted: false,
  is_active: true,
  available_qty: "3.000",
  in_stock: true,
  low_stock: true,
  created_at: "2026-01-11T10:00:00Z",
  updated_at: "2026-01-12T11:00:00Z",
};

function makeJsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("guest cart quantity validation and exact decimal hydration", () => {
  it("validates UNIT whole integers vs KG 3-decimal quantities", () => {
    expect(validateCartQuantityInput("2", "UNIT")).toEqual({
      ok: true,
      normalized: "2.000",
      milli: 2000n,
    });
    expect(validateCartQuantityInput("1.5", "UNIT").ok).toBe(false);
    expect(validateCartQuantityInput("1.250", "KG")).toEqual({
      ok: true,
      normalized: "1.250",
      milli: 1250n,
    });
    expect(validateCartQuantityInput("1.2345", "KG").ok).toBe(false);
    expect(validateCartQuantityInput("0", "UNIT").ok).toBe(false);
  });

  it("hydrates guest entries with live prices, DRS deposits, and change warnings", () => {
    const raisedApples: StorefrontProduct = {
      ...APPLES_PRODUCT,
      unit_price_incl_vat: "3.00",
    };
    const lowStockWater: StorefrontProduct = {
      ...WATER_PRODUCT,
      available_qty: "1.000",
    };

    const hydrated = hydrateGuestCartFromProducts(
      [
        {
          product_id: APPLES_ID,
          quantity: "1.500",
          substitution_pref: "ALLOW_SIMILAR",
          unit_price_snapshot_eur: "2.40",
          deposit_snapshot_eur: "0.00",
          tax_rate_snapshot: "0.0000",
        },
        {
          product_id: WATER_ID,
          quantity: "2.000",
          substitution_pref: "REFUND",
          unit_price_snapshot_eur: "1.23",
          deposit_snapshot_eur: "0.15",
          tax_rate_snapshot: "0.2300",
        },
      ],
      new Map([
        [APPLES_ID, raisedApples],
        [WATER_ID, lowStockWater],
      ]),
    );

    expect(hydrated.item_count).toBe(2);
    expect(hydrated.availability_advisory).toBe(true);
    expect(hydrated.has_warnings).toBe(true);
    expect(hydrated.has_price_changes).toBe(true);
    expect(hydrated.has_stock_issues).toBe(true);
    expect(hydrated.subtotal_incl_vat).toBe("6.96"); // 4.50 + 2.46
    expect(hydrated.deposit_total).toBe("0.30"); // 2 * 0.15
    expect(hydrated.estimated_total_incl_vat).toBe("7.26");
    expect(hydrated.items[0]?.price_changed).toBe(true);
    expect(hydrated.items[0]?.unit_price_delta_eur).toBe("0.60");
    expect(hydrated.items[1]?.insufficient_stock).toBe(true);
  });
});

describe("Storefront cart UI flows", () => {
  beforeEach(() => {
    clearGuestCartEntries();
    mockRouter.push.mockReset();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    clearGuestCartEntries();
  });

  it("supports guest add-to-cart, live cart hydration, price-change acknowledgment, and validation", async () => {
    let liveApplePrice = "2.40";
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/customer/auth/me")) {
        return Promise.resolve(
          makeJsonResponse({ authenticated: false, user: null, profile: null }),
        );
      }
      if (url.includes(`/api/catalogue/products/${APPLES_ID}`)) {
        return Promise.resolve(
          makeJsonResponse({ ...APPLES_PRODUCT, unit_price_incl_vat: liveApplePrice }),
        );
      }
      if (url.includes(`/api/catalogue/products/${WATER_ID}`)) {
        return Promise.resolve(makeJsonResponse(WATER_PRODUCT));
      }
      return Promise.resolve(makeJsonResponse({}, 404));
    });
    vi.stubGlobal("fetch", fetchMock);

    // Pre-seed guest storage with older price snapshot for apples and 2 bottles of water
    writeGuestCartEntries([
      {
        product_id: APPLES_ID,
        quantity: "1.500",
        substitution_pref: "ALLOW_SIMILAR",
        unit_price_snapshot_eur: "2.40",
        deposit_snapshot_eur: "0.00",
        tax_rate_snapshot: "0.0000",
      },
    ]);
    liveApplePrice = "3.00";

    render(
      <StorefrontCartProvider>
        <AddToCartControl product={WATER_PRODUCT} variant="detail" />
        <CartWorkspace />
      </StorefrontCartProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText(/unit price changed from eur 2\.40 to eur 3\.00/i)).toBeInTheDocument();
    });

    // Add 2 bottles of water from detail control
    const detailQtyInput = screen.getByLabelText(/quantity \(whole units\)/i);
    fireEvent.change(detailQtyInput, { target: { value: "2" } });
    fireEvent.click(screen.getByRole("button", { name: "Add to Cart" }));

    await waitFor(() => {
      expect(screen.getByText("€6.96")).toBeInTheDocument(); // 4.50 + 2.46 subtotal
      expect(screen.getByText("€0.30")).toBeInTheDocument(); // 2 * 0.15 DRS
      expect(screen.getByText("€7.26")).toBeInTheDocument();
    });

    // Reject fractional quantity on UNIT water item in CartWorkspace
    const waterQtyInput = screen.getByLabelText("Quantity for Sparkling Ballygowan Water");
    fireEvent.change(waterQtyInput, { target: { value: "1.5" } });
    const updateButtons = screen.getAllByRole("button", { name: "Update" });
    fireEvent.click(updateButtons[1]!);

    await waitFor(() => {
      expect(
        screen.getByText(/this item is sold per unit and requires a whole number quantity/i),
      ).toBeInTheDocument();
    });

    // Accept updated price clears the price change warning
    fireEvent.click(screen.getByRole("button", { name: /accept updated price \(€3\.00\)/i }));
    await waitFor(() => {
      expect(
        screen.queryByText(/unit price changed from eur 2\.40 to eur 3\.00/i),
      ).not.toBeInTheDocument();
    });
    expect(window.localStorage.getItem(GUEST_CART_STORAGE_KEY)).toContain('"3.00"');

    // Clear cart empties browser cart
    fireEvent.click(screen.getByRole("button", { name: "Clear Cart" }));
    await waitFor(() => {
      expect(screen.getByText("Your shopping cart is empty")).toBeInTheDocument();
    });
  });

  it("merges guest cart into customer account upon sign-in and displays merge notices and VAT", async () => {
    writeGuestCartEntries([
      {
        product_id: WATER_ID,
        quantity: "5.000",
        substitution_pref: "REFUND",
        unit_price_snapshot_eur: "1.23",
        deposit_snapshot_eur: "0.15",
        tax_rate_snapshot: "0.2300",
      },
    ]);

    const mergedServerCart: CartResponse = {
      id: "99999999-9999-4999-8999-999999999999",
      customer_id: "77777777-7777-4777-8777-777777777777",
      promo_code: null,
      items: [
        {
          id: WATER_ID,
          product_id: WATER_ID,
          sku: WATER_PRODUCT.sku,
          name: WATER_PRODUCT.name,
          slug: WATER_PRODUCT.slug,
          brand: WATER_PRODUCT.brand,
          image_url: null,
          pricing_unit: "UNIT",
          unit_display_label: WATER_PRODUCT.unit_display_label,
          quantity: "3.000",
          substitution_pref: "REFUND",
          is_active: true,
          available_qty: "3.000",
          in_stock: true,
          low_stock: true,
          unit_price_incl_vat: "1.23",
          deposit_amount_eur: "0.15",
          tax_category: WATER_PRODUCT.tax_category,
          unit_price_snapshot_eur: "1.23",
          deposit_snapshot_eur: "0.15",
          tax_rate_snapshot: "0.2300",
          price_changed: false,
          deposit_changed: false,
          tax_rate_changed: false,
          unit_price_delta_eur: "0.00",
          insufficient_stock: false,
          warnings: [],
          line_subtotal_incl_vat: "3.69",
          discount_allocated: "0.00",
          line_deposit_total: "0.45",
          line_vat_amount: "0.69",
          line_total_incl_vat: "4.14",
        },
      ],
      item_count: 1,
      availability_advisory: true,
      has_warnings: false,
      has_price_changes: false,
      has_stock_issues: false,
      subtotal_incl_vat: "3.69",
      discount_amount: "0.00",
      deposit_total: "0.45",
      vat_total: "0.69",
      vat_buckets: [
        {
          vat_rate: "0.2300",
          merchandise_gross_incl_vat: "3.69",
          merchandise_net_excl_vat: "3.00",
          merchandise_vat_amount: "0.69",
        },
      ],
      estimated_total_incl_vat: "4.14",
      tax_config_confirmed: true,
      updated_at: "2026-12-04T00:00:00Z",
    };

    const mergePayload: CartMergeResponse = {
      cart: mergedServerCart,
      notices: [
        {
          product_id: WATER_ID,
          code: "CAPPED_TO_STOCK",
          message: "Sparkling Ballygowan Water was capped at available stock (3.000).",
          requested_quantity: "5.000",
          applied_quantity: "3.000",
        },
      ],
    };

    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/customer/auth/me")) {
        return Promise.resolve(
          makeJsonResponse({ authenticated: false, user: null, profile: null }),
        );
      }
      if (url.includes(`/api/catalogue/products/${WATER_ID}`)) {
        return Promise.resolve(makeJsonResponse(WATER_PRODUCT));
      }
      if (url.includes("/api/customer/auth/login") && init?.method === "POST") {
        return Promise.resolve(
          makeJsonResponse({
            authenticated: true,
            user: {
              id: "88888888-8888-4888-8888-888888888888",
              email: "aoife@example.ie",
              role: "CUSTOMER",
              is_active: true,
              email_verified_at: null,
              created_at: "2026-12-01T10:00:00Z",
            },
            profile: {
              id: "77777777-7777-4777-8777-777777777777",
              user_id: "88888888-8888-4888-8888-888888888888",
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
        );
      }
      if (url.includes("/api/cart/merge") && init?.method === "POST") {
        return Promise.resolve(makeJsonResponse(mergePayload));
      }
      return Promise.resolve(makeJsonResponse({}, 404));
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCartProvider>
        <CustomerAuthCard />
        <CartWorkspace />
      </StorefrontCartProvider>,
    );

    await waitFor(() => {
      expect(screen.getByLabelText("Email address")).toBeInTheDocument();
    });

    fireEvent.change(screen.getByLabelText("Email address"), {
      target: { value: "aoife@example.ie" },
    });
    fireEvent.change(screen.getByLabelText("Password"), {
      target: { value: "Password123!" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Sign In & Sync Cart" }));

    await waitFor(() => {
      expect(screen.getByText("Guest cart merged into your account")).toBeInTheDocument();
      expect(
        screen.getByText("Sparkling Ballygowan Water was capped at available stock (3.000)."),
      ).toBeInTheDocument();
      expect(screen.getAllByText("€0.69").length).toBeGreaterThanOrEqual(1);
      expect(screen.getAllByText("€4.14").length).toBeGreaterThanOrEqual(1);
    });
    expect(mockRouter.push).toHaveBeenCalledWith("/cart");
    expect(window.localStorage.getItem(GUEST_CART_STORAGE_KEY)).toBeNull();
  });

  it("surfaces guest merge failures cleanly, retains local guest cart, and supports retry", async () => {
    writeGuestCartEntries([
      {
        product_id: WATER_ID,
        quantity: "2.000",
        substitution_pref: "ALLOW_SIMILAR",
        unit_price_snapshot_eur: "1.23",
        deposit_snapshot_eur: "0.15",
        tax_rate_snapshot: "0.2300",
      },
    ]);

    const emptyServerCart: CartResponse = {
      id: "99999999-9999-4999-8999-999999999999",
      customer_id: "77777777-7777-4777-8777-777777777777",
      promo_code: null,
      items: [],
      item_count: 0,
      availability_advisory: true,
      has_warnings: false,
      has_price_changes: false,
      has_stock_issues: false,
      subtotal_incl_vat: "0.00",
      discount_amount: "0.00",
      deposit_total: "0.00",
      vat_total: "0.00",
      vat_buckets: [],
      estimated_total_incl_vat: "0.00",
      tax_config_confirmed: true,
      updated_at: "2026-12-04T00:00:00Z",
    };

    const succeededMerge: CartMergeResponse = {
      cart: {
        ...emptyServerCart,
        item_count: 1,
      },
      notices: [
        {
          product_id: WATER_ID,
          code: "MERGED",
          message: "Added 2.000 of Sparkling Ballygowan Water to your cart.",
          requested_quantity: "2.000",
          applied_quantity: "2.000",
        },
      ],
    };

    let mergeAttempts = 0;
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/customer/auth/me")) {
        return Promise.resolve(
          makeJsonResponse({ authenticated: false, user: null, profile: null }),
        );
      }
      if (url.includes(`/api/catalogue/products/${WATER_ID}`)) {
        return Promise.resolve(makeJsonResponse(WATER_PRODUCT));
      }
      if (url.includes("/api/customer/auth/login") && init?.method === "POST") {
        return Promise.resolve(
          makeJsonResponse({
            authenticated: true,
            user: {
              id: "88888888-8888-4888-8888-888888888888",
              email: "aoife@example.ie",
              role: "CUSTOMER",
              is_active: true,
              email_verified_at: null,
              created_at: "2026-12-01T10:00:00Z",
            },
            profile: {
              id: "77777777-7777-4777-8777-777777777777",
              user_id: "88888888-8888-4888-8888-888888888888",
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
        );
      }
      if (url.includes("/api/cart/merge") && init?.method === "POST") {
        mergeAttempts += 1;
        if (mergeAttempts === 1) {
          return Promise.resolve(
            makeJsonResponse(
              { error: { code: "CART_SERVICE_UNAVAILABLE", message: "Cart merge temporarily offline." } },
              503,
            ),
          );
        }
        return Promise.resolve(makeJsonResponse(succeededMerge));
      }
      if (url.includes("/api/cart")) {
        return Promise.resolve(makeJsonResponse(emptyServerCart));
      }
      return Promise.resolve(makeJsonResponse({}, 404));
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCartProvider>
        <CustomerAuthCard />
      </StorefrontCartProvider>,
    );

    await waitFor(() => {
      expect(screen.getByLabelText("Email address")).toBeInTheDocument();
    });

    fireEvent.change(screen.getByLabelText("Email address"), {
      target: { value: "aoife@example.ie" },
    });
    fireEvent.change(screen.getByLabelText("Password"), {
      target: { value: "Password123!" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Sign In & Sync Cart" }));

    await waitFor(() => {
      expect(
        screen.getByText("Signed in, but your browser cart could not be merged yet."),
      ).toBeInTheDocument();
      expect(screen.getByText("Cart merge temporarily offline.")).toBeInTheDocument();
    });
    expect(mockRouter.push).not.toHaveBeenCalled();
    expect(window.localStorage.getItem(GUEST_CART_STORAGE_KEY)).toContain(WATER_ID);

    fireEvent.click(screen.getByRole("button", { name: "Retry Cart Merge" }));
    await waitFor(() => {
      expect(mockRouter.push).toHaveBeenCalledWith("/cart");
    });
    expect(window.localStorage.getItem(GUEST_CART_STORAGE_KEY)).toBeNull();
  });

  it("resets authStatus to guest cleanly when a cart BFF request returns 401 session expired", async () => {
    const authCart: CartResponse = {
      id: "99999999-9999-4999-8999-999999999999",
      customer_id: "77777777-7777-4777-8777-777777777777",
      promo_code: null,
      items: [
        {
          id: WATER_ID,
          product_id: WATER_ID,
          sku: WATER_PRODUCT.sku,
          name: WATER_PRODUCT.name,
          slug: WATER_PRODUCT.slug,
          brand: WATER_PRODUCT.brand,
          image_url: null,
          pricing_unit: "UNIT",
          unit_display_label: WATER_PRODUCT.unit_display_label,
          quantity: "1.000",
          substitution_pref: "ALLOW_SIMILAR",
          is_active: true,
          available_qty: "8.000",
          in_stock: true,
          low_stock: false,
          unit_price_incl_vat: "3.00",
          deposit_amount_eur: "0.15",
          tax_category: WATER_PRODUCT.tax_category,
          unit_price_snapshot_eur: "3.00",
          deposit_snapshot_eur: "0.15",
          tax_rate_snapshot: "0.2300",
          price_changed: false,
          deposit_changed: false,
          tax_rate_changed: false,
          unit_price_delta_eur: "0.00",
          insufficient_stock: false,
          warnings: [],
          line_subtotal_incl_vat: "3.00",
          discount_allocated: "0.00",
          line_deposit_total: "0.15",
          line_vat_amount: "0.56",
          line_total_incl_vat: "3.15",
        },
      ],
      item_count: 1,
      availability_advisory: true,
      has_warnings: false,
      has_price_changes: false,
      has_stock_issues: false,
      subtotal_incl_vat: "3.00",
      discount_amount: "0.00",
      deposit_total: "0.15",
      vat_total: "0.56",
      vat_buckets: [],
      estimated_total_incl_vat: "3.15",
      tax_config_confirmed: true,
      updated_at: "2026-12-05T10:00:00Z",
    };

    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/customer/auth/me")) {
        return Promise.resolve(
          makeJsonResponse({
            authenticated: true,
            user: {
              id: "88888888-8888-4888-8888-888888888888",
              email: "aoife@example.ie",
              role: "CUSTOMER",
              is_active: true,
              email_verified_at: null,
              created_at: "2026-12-01T10:00:00Z",
            },
            profile: {
              id: "77777777-7777-4777-8777-777777777777",
              user_id: "88888888-8888-4888-8888-888888888888",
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
        );
      }
      if (url.endsWith("/api/cart") && (!init?.method || init.method === "GET")) {
        return Promise.resolve(makeJsonResponse(authCart));
      }
      if (url.includes("/api/cart/items/") && init?.method === "DELETE") {
        return Promise.resolve(
          makeJsonResponse(
            { error: { code: "SESSION_EXPIRED", message: "Your session has expired." } },
            401,
          ),
        );
      }
      return Promise.resolve(makeJsonResponse({}, 404));
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCartProvider>
        <SiteHeader variant="storefront" />
        <CartWorkspace />
      </StorefrontCartProvider>,
    );

    await waitFor(() => {
      expect(screen.getByRole("link", { name: /proceed to checkout/i })).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /^remove$/i }));

    await waitFor(() => {
      expect(
        screen.getByText(/your session has expired\. please sign in again\./i),
      ).toBeInTheDocument();
      expect(screen.getByRole("link", { name: /^sign in$/i })).toHaveAttribute(
        "href",
        "/account",
      );
    });
  });

  it("renders product photography with object-contain and runtime error fallback in the cart", async () => {
    writeGuestCartEntries([
      {
        product_id: APPLES_ID,
        quantity: "1.000",
        substitution_pref: "ALLOW_SIMILAR",
        unit_price_snapshot_eur: "2.40",
        deposit_snapshot_eur: "0.00",
        tax_rate_snapshot: "0.0000",
      },
    ]);

    const applesWithImage: StorefrontProduct = {
      ...APPLES_PRODUCT,
      image_url: "/images/products/rooster-potatoes-kg.webp",
    };

    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/customer/auth/me")) {
        return Promise.resolve(makeJsonResponse({ authenticated: false, user: null, profile: null }));
      }
      if (url.includes(`/api/catalogue/products/${APPLES_ID}`)) {
        return Promise.resolve(makeJsonResponse(applesWithImage));
      }
      return Promise.resolve(makeJsonResponse({}, 404));
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCartProvider>
        <CartWorkspace />
      </StorefrontCartProvider>,
    );

    const cartImg = await screen.findByAltText("Irish Honeycrisp Apples");
    expect(cartImg).toHaveClass("object-contain");

    fireEvent.error(cartImg);
    expect(screen.queryByAltText("Irish Honeycrisp Apples")).not.toBeInTheDocument();
    expect(screen.getByTestId("product-image-fallback")).toBeInTheDocument();
  });

  it("syncs header cart count on guest removal and omits default substitution override during merge", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/customer/auth/me")) {
        return makeJsonResponse({ authenticated: false, user: null, profile: null });
      }
      if (url.includes(`/api/catalogue/products/${APPLES_ID}`)) {
        return makeJsonResponse(APPLES_PRODUCT);
      }
      if (url.endsWith("/api/customer/auth/register") && init?.method === "POST") {
        return makeJsonResponse({
          authenticated: true,
          user: {
            id: "88888888-8888-4888-8888-888888888888",
            email: "newshopper@example.ie",
            role: "CUSTOMER",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-01T10:00:00Z",
          },
          profile: {
            id: "77777777-7777-4777-8777-777777777777",
            user_id: "88888888-8888-4888-8888-888888888888",
            email: "newshopper@example.ie",
            first_name: "Niamh",
            last_name: "Kelly",
            phone: "+353871234567",
            default_substitution_pref: "REFUND",
            marketing_opt_in: false,
            anonymized_at: null,
            created_at: "2026-12-01T10:00:00Z",
            updated_at: "2026-12-01T10:00:00Z",
          },
        });
      }
      if (url.endsWith("/api/cart/merge") && init?.method === "POST") {
        return makeJsonResponse({
          cart: {
            id: "11111111-1111-4111-8111-111111111111",
            customer_id: "77777777-7777-4777-8777-777777777777",
            promo_code: null,
            promo_discount_incl_vat: "0.00",
            items: [],
            subtotal_excl_vat: "2.40",
            vat_total: "0.00",
            deposit_total: "0.00",
            subtotal_incl_vat: "2.40",
            estimated_total_incl_vat: "2.40",
            vat_breakdown: [],
            price_changed_count: 0,
            has_blocking_warnings: false,
            updated_at: "2026-12-01T10:00:00Z",
          },
          notices: [],
        });
      }
      return makeJsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCartProvider>
        <SiteHeader variant="storefront" />
        <AddToCartControl product={APPLES_PRODUCT} variant="card" />
        <CartWorkspace />
      </StorefrontCartProvider>,
    );

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /add 1 kg to cart/i })).toBeEnabled();
    });
    fireEvent.click(screen.getByRole("button", { name: /add 1 kg to cart/i }));

    await waitFor(() => {
      expect(screen.getByLabelText("1 items in cart")).toBeInTheDocument();
      expect(screen.getByRole("button", { name: /^remove$/i })).toBeInTheDocument();
    });

    // Remove while guest -> badge drops immediately to 0
    fireEvent.click(screen.getByRole("button", { name: /^remove$/i }));
    await waitFor(() => {
      expect(screen.getByLabelText("0 items in cart")).toBeInTheDocument();
    });

    // Re-add and verify stored GuestCartEntry does not force ALLOW_SIMILAR override
    fireEvent.click(screen.getByRole("button", { name: /add 1 kg to cart/i }));
    await waitFor(() => {
      expect(screen.getByLabelText("1 items in cart")).toBeInTheDocument();
    });
    const stored = JSON.parse(
      window.localStorage.getItem("grocery_guest_cart_v1") ?? "[]",
    ) as Array<Record<string, unknown>>;
    expect(stored[0]?.substitution_pref ?? null).toBeNull();
  });
});
