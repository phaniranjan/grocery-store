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
const mockSearchParams = new URLSearchParams("next=/checkout");

vi.mock("next/navigation", () => ({
  useRouter: () => mockRouter,
  useSearchParams: () => mockSearchParams,
}));

import { SiteHeader } from "@/components/layout/site-header";
import { StorefrontCartProvider } from "@/components/storefront/cart-provider";
import { CartWorkspace } from "@/components/storefront/cart-workspace";
import { CustomerAuthCard, resolveSafeNextPath } from "@/components/storefront/customer-auth-card";
import { clearGuestCartEntries, writeGuestCartEntries } from "@/lib/cart/guest-cart";
import type { CartResponse } from "@/lib/cart/types";
import type { StorefrontProduct } from "@/lib/catalogue/types";
import type { CustomerAddressResponse, CustomerProfileResponse } from "@/lib/customers/types";

const WATER_ID = "44444444-4444-4444-8444-444444444444";
const CUSTOMER_ID = "88888888-8888-4888-8888-888888888888";
const PROFILE_ID = "77777777-7777-4777-8777-777777777777";
const ADDRESS_1_ID = "11111111-1111-4111-8111-111111111111";
const ADDRESS_2_ID = "22222222-2222-4222-8222-222222222222";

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
  unit_price_incl_vat: "10.00",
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
  available_qty: "10.000",
  in_stock: true,
  low_stock: false,
  created_at: "2026-01-11T10:00:00Z",
  updated_at: "2026-01-12T11:00:00Z",
};

const BASE_PROFILE: CustomerProfileResponse = {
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
};

const BASE_CART: CartResponse = {
  id: "99999999-9999-4999-8999-999999999999",
  customer_id: CUSTOMER_ID,
  promo_code: null,
  promo_warning: null,
  promo_warning_code: null,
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
      substitution_pref: "ALLOW_SIMILAR",
      is_active: true,
      available_qty: "10.000",
      in_stock: true,
      low_stock: false,
      unit_price_incl_vat: "10.00",
      deposit_amount_eur: "0.15",
      tax_category: WATER_PRODUCT.tax_category,
      unit_price_snapshot_eur: "10.00",
      deposit_snapshot_eur: "0.15",
      tax_rate_snapshot: "0.2300",
      price_changed: false,
      deposit_changed: false,
      tax_rate_changed: false,
      unit_price_delta_eur: "0.00",
      insufficient_stock: false,
      warnings: [],
      line_subtotal_incl_vat: "30.00",
      discount_allocated: "0.00",
      line_deposit_total: "0.45",
      line_vat_amount: "5.61",
      line_total_incl_vat: "30.45",
    },
  ],
  item_count: 1,
  availability_advisory: true,
  has_warnings: false,
  has_price_changes: false,
  has_stock_issues: false,
  subtotal_incl_vat: "30.00",
  discount_amount: "0.00",
  deposit_total: "0.45",
  vat_total: "5.61",
  vat_buckets: [
    {
      vat_rate: "0.2300",
      merchandise_gross_incl_vat: "30.00",
      merchandise_net_excl_vat: "24.39",
      merchandise_vat_amount: "5.61",
    },
  ],
  estimated_total_incl_vat: "30.45",
  tax_config_confirmed: true,
  updated_at: "2026-12-04T00:00:00Z",
};

function makeJsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("Increment 3A — cart promo codes, checkout entry, header links, and account management", () => {
  beforeEach(() => {
    clearGuestCartEntries();
    mockRouter.push.mockReset();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    clearGuestCartEntries();
  });

  it("prompts guests to sign in to checkout and routes authenticated carts via promo apply/remove", async () => {
    writeGuestCartEntries([
      {
        product_id: WATER_ID,
        quantity: "1.000",
        substitution_pref: "ALLOW_SIMILAR",
        unit_price_snapshot_eur: "10.00",
        deposit_snapshot_eur: "0.15",
        tax_rate_snapshot: "0.2300",
      },
    ]);

    const guestFetch = vi.fn((input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/customer/auth/me")) {
        return Promise.resolve(makeJsonResponse({ authenticated: false, user: null, profile: null }));
      }
      if (url.includes(`/api/catalogue/products/${WATER_ID}`)) {
        return Promise.resolve(makeJsonResponse(WATER_PRODUCT));
      }
      return Promise.resolve(makeJsonResponse({}, 404));
    });
    vi.stubGlobal("fetch", guestFetch);

    const { unmount } = render(
      <StorefrontCartProvider>
        <CartWorkspace />
      </StorefrontCartProvider>,
    );

    await waitFor(() => {
      expect(screen.getByRole("link", { name: /sign in to checkout/i })).toHaveAttribute(
        "href",
        "/account?next=/checkout",
      );
    });
    expect(screen.getByText(/sign in to apply a promo code/i)).toBeInTheDocument();
    unmount();
    clearGuestCartEntries();

    let currentCart: CartResponse = BASE_CART;
    const authFetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/customer/auth/me")) {
        return makeJsonResponse({
          authenticated: true,
          user: {
            id: CUSTOMER_ID,
            email: "aoife@example.ie",
            role: "CUSTOMER",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-01T10:00:00Z",
          },
          profile: BASE_PROFILE,
        });
      }
      if (url.endsWith("/api/cart") && (!init?.method || init.method === "GET")) {
        return makeJsonResponse(currentCart);
      }
      if (url.endsWith("/api/cart/promo") && init?.method === "POST") {
        const body = JSON.parse(String(init.body)) as { code: string };
        if (body.code === "BADCODE") {
          return makeJsonResponse(
            {
              error: {
                code: "PROMO_CODE_INVALID",
                message: "Promo code BADCODE was not found.",
              },
            },
            422,
          );
        }
        currentCart = {
          ...BASE_CART,
          promo_code: "SAVE5",
          discount_amount: "5.00",
          vat_total: "4.67",
          estimated_total_incl_vat: "25.45",
        };
        return makeJsonResponse(currentCart);
      }
      if (url.endsWith("/api/cart/promo") && init?.method === "DELETE") {
        currentCart = BASE_CART;
        return makeJsonResponse(currentCart);
      }
      return makeJsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", authFetch);

    render(
      <StorefrontCartProvider>
        <SiteHeader variant="storefront" />
        <CartWorkspace />
      </StorefrontCartProvider>,
    );

    await waitFor(() => {
      expect(screen.getByRole("link", { name: /proceed to checkout/i })).toHaveAttribute(
        "href",
        "/checkout",
      );
      expect(screen.getByRole("link", { name: /^orders$/i })).toHaveAttribute("href", "/orders");
    });

    // Reject invalid promo code cleanly
    const promoInput = screen.getByLabelText(/promo code/i);
    fireEvent.change(promoInput, { target: { value: "BADCODE" } });
    fireEvent.click(screen.getByRole("button", { name: /^apply$/i }));

    await waitFor(() => {
      expect(screen.getByText("Promo code BADCODE was not found.")).toBeInTheDocument();
    });

    // Apply valid promo code
    fireEvent.change(promoInput, { target: { value: "save5" } });
    fireEvent.click(screen.getByRole("button", { name: /^apply$/i }));

    await waitFor(() => {
      expect(screen.getByText("SAVE5")).toBeInTheDocument();
      expect(screen.getByText("-€5.00")).toBeInTheDocument();
      expect(screen.getByText("€25.45")).toBeInTheDocument();
    });

    // Remove promo code
    fireEvent.click(screen.getByRole("button", { name: /remove promo/i }));
    await waitFor(() => {
      expect(screen.queryByText("SAVE5")).not.toBeInTheDocument();
      expect(screen.getAllByText("€30.45").length).toBeGreaterThanOrEqual(1);
    });
  });

  it("blocks checkout link when cart has unresolved warnings", async () => {
    const warnedCart: CartResponse = {
      ...BASE_CART,
      has_warnings: true,
      has_price_changes: true,
      items: [
        {
          ...BASE_CART.items[0]!,
          price_changed: true,
          unit_price_delta_eur: "1.00",
          warnings: [{ code: "PRICE_CHANGED", message: "Unit price changed from EUR 9.00 to EUR 10.00." }],
        },
      ],
    };

    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/customer/auth/me")) {
        return Promise.resolve(
          makeJsonResponse({
            authenticated: true,
            user: {
              id: CUSTOMER_ID,
              email: "aoife@example.ie",
              role: "CUSTOMER",
              is_active: true,
              email_verified_at: null,
              created_at: "2026-12-01T10:00:00Z",
            },
            profile: BASE_PROFILE,
          }),
        );
      }
      if (url.endsWith("/api/cart")) {
        return Promise.resolve(makeJsonResponse(warnedCart));
      }
      return Promise.resolve(makeJsonResponse({}, 404));
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCartProvider>
        <CartWorkspace />
      </StorefrontCartProvider>,
    );

    await waitFor(() => {
      const blockedBtn = screen.getByRole("button", { name: /proceed to checkout/i });
      expect(blockedBtn).toBeDisabled();
    });
    expect(screen.queryByRole("link", { name: /proceed to checkout/i })).not.toBeInTheDocument();
  });

  it("lets authenticated customers edit profile details and manage saved addresses in /account", async () => {
    let profileState: CustomerProfileResponse = BASE_PROFILE;
    let addressesState: CustomerAddressResponse[] = [
      {
        id: ADDRESS_1_ID,
        customer_id: PROFILE_ID,
        label: "Home",
        line_1: "14 Grafton Street",
        line_2: null,
        city: "Dublin",
        county: "Dublin",
        eircode: "D02 X285",
        delivery_notes: "Ring bell",
        is_default: true,
        created_at: "2026-12-01T10:00:00Z",
      },
    ];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/customer/auth/me")) {
        return makeJsonResponse({
          authenticated: true,
          user: {
            id: CUSTOMER_ID,
            email: "aoife@example.ie",
            role: "CUSTOMER",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-01T10:00:00Z",
          },
          profile: profileState,
        });
      }
      if (url.endsWith("/api/cart")) {
        return makeJsonResponse(BASE_CART);
      }
      if (url.endsWith("/api/customer/profile") && (!init?.method || init.method === "GET")) {
        return makeJsonResponse(profileState);
      }
      if (url.endsWith("/api/customer/profile") && init?.method === "PATCH") {
        const patch = JSON.parse(String(init.body)) as Partial<CustomerProfileResponse>;
        profileState = { ...profileState, ...patch };
        return makeJsonResponse(profileState);
      }
      if (url.endsWith("/api/customer/addresses") && (!init?.method || init.method === "GET")) {
        return makeJsonResponse(addressesState);
      }
      if (url.endsWith("/api/customer/addresses") && init?.method === "POST") {
        const body = JSON.parse(String(init.body)) as Omit<
          CustomerAddressResponse,
          "id" | "customer_id" | "created_at" | "updated_at"
        >;
        const created: CustomerAddressResponse = {
          ...body,
          id: ADDRESS_2_ID,
          customer_id: PROFILE_ID,
          created_at: "2026-12-05T09:00:00Z",
        };
        if (created.is_default) {
          addressesState = addressesState.map((a) => ({ ...a, is_default: false }));
        }
        addressesState = [...addressesState, created];
        return makeJsonResponse(created, 201);
      }
      if (url.endsWith(`/api/customer/addresses/${ADDRESS_1_ID}`) && init?.method === "DELETE") {
        addressesState = addressesState.filter((a) => a.id !== ADDRESS_1_ID);
        return new Response(null, { status: 204 });
      }
      return makeJsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCartProvider>
        <CustomerAuthCard />
      </StorefrontCartProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText("14 Grafton Street")).toBeInTheDocument();
      expect(screen.getByLabelText("First name")).toHaveValue("Aoife");
    });

    // Update profile
    fireEvent.change(screen.getByLabelText("First name"), { target: { value: "Saoirse" } });
    fireEvent.click(screen.getByRole("button", { name: /save profile/i }));

    await waitFor(() => {
      expect(screen.getByText(/profile preferences saved/i)).toBeInTheDocument();
      expect(screen.getByText("Saoirse Byrne")).toBeInTheDocument();
    });

    // Add a second address and set as default
    fireEvent.change(screen.getByLabelText("Address label"), { target: { value: "Office" } });
    fireEvent.change(screen.getByLabelText("Address line 1"), {
      target: { value: "25 Merrion Row" },
    });
    fireEvent.change(screen.getByLabelText("City"), { target: { value: "Dublin" } });
    fireEvent.change(screen.getByLabelText("County"), { target: { value: "Dublin" } });
    fireEvent.change(screen.getByLabelText("Eircode"), { target: { value: "D02 K516" } });
    fireEvent.click(screen.getByLabelText(/set as default delivery address/i));
    fireEvent.click(screen.getByRole("button", { name: /add address/i }));

    await waitFor(() => {
      expect(screen.getByText("25 Merrion Row")).toBeInTheDocument();
    });

    // Remove first address
    const removeButtons = screen.getAllByRole("button", { name: /^remove$/i });
    fireEvent.click(removeButtons[0]!);

    await waitFor(() => {
      expect(screen.queryByText("14 Grafton Street")).not.toBeInTheDocument();
      expect(screen.getByText("25 Merrion Row")).toBeInTheDocument();
    });
  });

  it("keeps new address unchecked when an existing default address loads asynchronously", async () => {
    const existingDefault: CustomerAddressResponse = {
      id: ADDRESS_1_ID,
      customer_id: PROFILE_ID,
      label: "Home",
      line_1: "14 Grafton Street",
      line_2: null,
      city: "Dublin",
      county: "Dublin",
      eircode: "D02 X285",
      delivery_notes: null,
      is_default: true,
      created_at: "2026-12-01T10:00:00Z",
    };

    let resolveAddresses!: (resp: Response) => void;
    const delayedAddressesPromise = new Promise<Response>((resolve) => {
      resolveAddresses = resolve;
    });
    const postedPayloads: Array<Record<string, unknown>> = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/customer/auth/me")) {
        return makeJsonResponse({
          authenticated: true,
          user: {
            id: CUSTOMER_ID,
            email: "aoife@example.ie",
            role: "CUSTOMER",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-01T10:00:00Z",
          },
          profile: BASE_PROFILE,
        });
      }
      if (url.endsWith("/api/cart")) {
        return makeJsonResponse(BASE_CART);
      }
      if (url.endsWith("/api/customer/profile")) {
        return makeJsonResponse(BASE_PROFILE);
      }
      if (url.endsWith("/api/customer/addresses") && (!init?.method || init.method === "GET")) {
        return delayedAddressesPromise;
      }
      if (url.endsWith("/api/customer/addresses") && init?.method === "POST") {
        const body = JSON.parse(String(init.body)) as Record<string, unknown>;
        postedPayloads.push(body);
        return makeJsonResponse(
          {
            ...body,
            id: ADDRESS_2_ID,
            customer_id: PROFILE_ID,
            created_at: "2026-12-05T09:05:00Z",
          },
          201,
        );
      }
      return makeJsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCartProvider>
        <CustomerAuthCard />
      </StorefrontCartProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText("Loading delivery address form...")).toBeInTheDocument();
    });

    resolveAddresses(makeJsonResponse([existingDefault]));

    await waitFor(() => {
      expect(screen.getByText("14 Grafton Street")).toBeInTheDocument();
    });

    const defaultCheckbox = screen.getByLabelText(/set as default delivery address/i);
    expect(defaultCheckbox).not.toBeChecked();

    fireEvent.change(screen.getByLabelText("Address label"), { target: { value: "Work" } });
    fireEvent.change(screen.getByLabelText("Address line 1"), {
      target: { value: "10 Baggot Street" },
    });
    fireEvent.change(screen.getByLabelText("City"), { target: { value: "Dublin" } });
    fireEvent.change(screen.getByLabelText("County"), { target: { value: "Dublin" } });
    fireEvent.change(screen.getByLabelText("Eircode"), { target: { value: "D02 Y123" } });
    fireEvent.click(screen.getByRole("button", { name: /add address/i }));

    await waitFor(() => {
      expect(screen.getByText("10 Baggot Street")).toBeInTheDocument();
    });

    expect(postedPayloads).toHaveLength(1);
    expect(postedPayloads[0]?.is_default).toBe(false);
    expect(screen.getAllByText("Default")).toHaveLength(1);
  });

  it("defaults first address, resets checkbox for second address, and honors explicit opt-in", async () => {
    let addressesState: CustomerAddressResponse[] = [];
    const postedPayloads: Array<Record<string, unknown>> = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/customer/auth/me")) {
        return makeJsonResponse({
          authenticated: true,
          user: {
            id: CUSTOMER_ID,
            email: "aoife@example.ie",
            role: "CUSTOMER",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-01T10:00:00Z",
          },
          profile: BASE_PROFILE,
        });
      }
      if (url.endsWith("/api/cart")) {
        return makeJsonResponse(BASE_CART);
      }
      if (url.endsWith("/api/customer/profile")) {
        return makeJsonResponse(BASE_PROFILE);
      }
      if (url.endsWith("/api/customer/addresses") && (!init?.method || init.method === "GET")) {
        return makeJsonResponse(addressesState);
      }
      if (url.endsWith("/api/customer/addresses") && init?.method === "POST") {
        const body = JSON.parse(String(init.body)) as Omit<
          CustomerAddressResponse,
          "id" | "customer_id" | "created_at"
        >;
        postedPayloads.push(body);
        const created: CustomerAddressResponse = {
          ...body,
          id: `00000000-0000-4000-8000-00000000000${postedPayloads.length}`,
          customer_id: PROFILE_ID,
          created_at: "2026-12-05T09:10:00Z",
        };
        if (created.is_default) {
          addressesState = addressesState.map((a) => ({ ...a, is_default: false }));
        }
        addressesState = [...addressesState, created];
        return makeJsonResponse(created, 201);
      }
      return makeJsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCartProvider>
        <CustomerAuthCard />
      </StorefrontCartProvider>,
    );

    // 1. Starts empty -> first address defaults to checked
    await waitFor(() => {
      expect(screen.getByLabelText(/set as default delivery address/i)).toBeChecked();
    });

    fireEvent.change(screen.getByLabelText("Address label"), { target: { value: "Home" } });
    fireEvent.change(screen.getByLabelText("Address line 1"), {
      target: { value: "14 Grafton Street" },
    });
    fireEvent.change(screen.getByLabelText("City"), { target: { value: "Dublin" } });
    fireEvent.change(screen.getByLabelText("County"), { target: { value: "Dublin" } });
    fireEvent.change(screen.getByLabelText("Eircode"), { target: { value: "D02 X285" } });
    fireEvent.click(screen.getByRole("button", { name: /add address/i }));

    await waitFor(() => {
      expect(screen.getByText("14 Grafton Street")).toBeInTheDocument();
    });
    expect(postedPayloads[0]?.is_default).toBe(true);

    // 2. After adding first address, next address form resets to unchecked
    expect(screen.getByLabelText(/set as default delivery address/i)).not.toBeChecked();

    fireEvent.change(screen.getByLabelText("Address label"), { target: { value: "Parents" } });
    fireEvent.change(screen.getByLabelText("Address line 1"), {
      target: { value: "52 Patrick Street" },
    });
    fireEvent.change(screen.getByLabelText("City"), { target: { value: "Cork" } });
    fireEvent.change(screen.getByLabelText("County"), { target: { value: "Cork" } });
    fireEvent.change(screen.getByLabelText("Eircode"), { target: { value: "T12 E123" } });
    fireEvent.click(screen.getByRole("button", { name: /add address/i }));

    await waitFor(() => {
      expect(screen.getByText("52 Patrick Street")).toBeInTheDocument();
    });
    expect(postedPayloads[1]?.is_default).toBe(false);
    expect(screen.getByLabelText(/set as default delivery address/i)).not.toBeChecked();

    // 3. Explicit user opt-in promotes new address to default, then resets to unchecked
    fireEvent.change(screen.getByLabelText("Address label"), { target: { value: "Studio" } });
    fireEvent.change(screen.getByLabelText("Address line 1"), {
      target: { value: "9 Dame Street" },
    });
    fireEvent.change(screen.getByLabelText("City"), { target: { value: "Dublin" } });
    fireEvent.change(screen.getByLabelText("County"), { target: { value: "Dublin" } });
    fireEvent.change(screen.getByLabelText("Eircode"), { target: { value: "D02 P901" } });
    fireEvent.click(screen.getByLabelText(/set as default delivery address/i));
    expect(screen.getByLabelText(/set as default delivery address/i)).toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: /add address/i }));

    await waitFor(() => {
      expect(screen.getByText("9 Dame Street")).toBeInTheDocument();
    });
    expect(postedPayloads[2]?.is_default).toBe(true);
    expect(screen.getAllByText("Default")).toHaveLength(1);
    expect(screen.getByLabelText(/set as default delivery address/i)).not.toBeChecked();
  });

  it("sanitizes control characters and unsafe destinations in next redirect path", () => {
    expect(resolveSafeNextPath("/orders/123?tab=items")).toBe("/orders/123?tab=items");
    expect(resolveSafeNextPath("/\t/evil.com")).toBe("/cart");
    expect(resolveSafeNextPath("/\n/evil.com")).toBe("/cart");
    expect(resolveSafeNextPath("//evil.com")).toBe("/cart");
    expect(resolveSafeNextPath("/\\evil.com")).toBe("/cart");
    expect(resolveSafeNextPath("https://evil.com")).toBe("/cart");
    expect(resolveSafeNextPath(null)).toBe("/cart");
  });

  it("resets Account hub to guest sign-in form when a profile or address BFF request returns 401", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/customer/auth/me")) {
        return makeJsonResponse({
          authenticated: true,
          user: {
            id: CUSTOMER_ID,
            email: "aoife@example.ie",
            role: "CUSTOMER",
            is_active: true,
            email_verified_at: null,
            created_at: "2026-12-01T10:00:00Z",
          },
          profile: BASE_PROFILE,
        });
      }
      if (url.endsWith("/api/cart")) {
        return makeJsonResponse(BASE_CART);
      }
      if (url.endsWith("/api/customer/profile") && init?.method === "PATCH") {
        return makeJsonResponse(
          { error: { code: "SESSION_EXPIRED", message: "Your session has expired." } },
          401,
        );
      }
      if (url.endsWith("/api/customer/profile")) {
        return makeJsonResponse(BASE_PROFILE);
      }
      if (url.endsWith("/api/customer/addresses")) {
        return makeJsonResponse([]);
      }
      return makeJsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCartProvider>
        <CustomerAuthCard />
      </StorefrontCartProvider>,
    );

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /save profile/i })).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /save profile/i }));

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /sign in & sync cart/i })).toBeInTheDocument();
    });
  });

  it("validates registration password length and Irish phone format in UI without calling backend", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/customer/auth/me")) {
        return makeJsonResponse({ authenticated: false, user: null, profile: null });
      }
      return makeJsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCartProvider>
        <CustomerAuthCard />
      </StorefrontCartProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: /create account/i }));
    fireEvent.change(screen.getByLabelText("First name"), { target: { value: "Aoife" } });
    fireEvent.change(screen.getByLabelText("Last name"), { target: { value: "Byrne" } });
    fireEvent.change(screen.getByLabelText("Email address"), {
      target: { value: "aoife@example.ie" },
    });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "short" } });
    fireEvent.change(screen.getByLabelText(/mobile phone/i), { target: { value: "abcde" } });
    fireEvent.submit(screen.getByRole("button", { name: /create account & sync cart/i }));

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(/at least 10 characters/i);
    });
    expect(fetchMock).not.toHaveBeenCalledWith(
      "/api/customer/auth/register",
      expect.anything(),
    );

    fireEvent.change(screen.getByLabelText("Password"), {
      target: { value: "StrongPassword123!" },
    });
    fireEvent.submit(screen.getByRole("button", { name: /create account & sync cart/i }));

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(/irish.*or international/i);
    });
    expect(
      screen.getByRole("button", { name: /create account & sync cart/i }).closest("form"),
    ).toHaveAttribute("novalidate");
  });
});
