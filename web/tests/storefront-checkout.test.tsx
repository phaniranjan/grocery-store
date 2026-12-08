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
const mockSearchParams = new URLSearchParams("");

vi.mock("next/navigation", () => ({
  useRouter: () => mockRouter,
  useSearchParams: () => mockSearchParams,
}));

import { StorefrontCartProvider } from "@/components/storefront/cart-provider";
import { CheckoutWorkspace } from "@/components/storefront/checkout-workspace";
import { clearGuestCartEntries } from "@/lib/cart/guest-cart";
import type { CartResponse } from "@/lib/cart/types";
import type { CheckoutPreviewResponse } from "@/lib/checkout/types";
import type { CustomerAddressResponse, CustomerProfileResponse } from "@/lib/customers/types";
import type { PublicSlotListResponse } from "@/lib/slots/types";

const WATER_ID = "44444444-4444-4444-8444-444444444444";
const CUSTOMER_ID = "88888888-8888-4888-8888-888888888888";
const PROFILE_ID = "77777777-7777-4777-8777-777777777777";
const ADDRESS_1_ID = "11111111-1111-4111-8111-111111111111";
const ADDRESS_2_ID = "22222222-2222-4222-8222-222222222222";
const DELIVERY_SLOT_1 = "aaaa1111-1111-4111-8111-111111111111";
const DELIVERY_SLOT_FULL = "aaaa2222-2222-4222-8222-222222222222";
const COLLECTION_SLOT_1 = "bbbb1111-1111-4111-8111-111111111111";

const PROFILE: CustomerProfileResponse = {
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
      sku: "DRK-SPK-002",
      name: "Sparkling Ballygowan Water",
      slug: "sparkling-ballygowan-water",
      brand: "Ballygowan",
      image_url: null,
      pricing_unit: "UNIT",
      unit_display_label: "500 ml bottle",
      quantity: "4.000",
      substitution_pref: "ALLOW_SIMILAR",
      is_active: true,
      available_qty: "12.000",
      in_stock: true,
      low_stock: false,
      unit_price_incl_vat: "6.00",
      deposit_amount_eur: "0.15",
      tax_category: {
        id: "66666666-6666-4666-8666-666666666666",
        code: "STANDARD_23",
        name: "Standard VAT",
        rate: "0.2300",
      },
      unit_price_snapshot_eur: "6.00",
      deposit_snapshot_eur: "0.15",
      tax_rate_snapshot: "0.2300",
      price_changed: false,
      deposit_changed: false,
      tax_rate_changed: false,
      unit_price_delta_eur: "0.00",
      insufficient_stock: false,
      warnings: [],
      line_subtotal_incl_vat: "24.00",
      discount_allocated: "0.00",
      line_deposit_total: "0.60",
      line_vat_amount: "4.49",
      line_total_incl_vat: "24.60",
    },
  ],
  item_count: 1,
  availability_advisory: true,
  has_warnings: false,
  has_price_changes: false,
  has_stock_issues: false,
  subtotal_incl_vat: "24.00",
  discount_amount: "0.00",
  deposit_total: "0.60",
  vat_total: "4.49",
  vat_buckets: [
    {
      vat_rate: "0.2300",
      merchandise_gross_incl_vat: "24.00",
      merchandise_net_excl_vat: "19.51",
      merchandise_vat_amount: "4.49",
    },
  ],
  estimated_total_incl_vat: "24.60",
  tax_config_confirmed: true,
  updated_at: "2026-12-05T08:00:00Z",
};

const ADDRESS_DUBLIN: CustomerAddressResponse = {
  id: ADDRESS_1_ID,
  customer_id: PROFILE_ID,
  label: "Home",
  line_1: "14 Grafton Street",
  line_2: null,
  city: "Dublin",
  county: "Dublin",
  eircode: "D02 X285",
  delivery_notes: "Leave by porch",
  is_default: true,
  created_at: "2026-12-01T10:00:00Z",
};

const ADDRESS_OUTSIDE: CustomerAddressResponse = {
  id: ADDRESS_2_ID,
  customer_id: PROFILE_ID,
  label: "Galway Cottage",
  line_1: "1 Eyre Square",
  line_2: null,
  city: "Galway",
  county: "Galway",
  eircode: "H91 E123",
  delivery_notes: null,
  is_default: false,
  created_at: "2026-12-02T10:00:00Z",
};

const DELIVERY_SLOTS_D02: PublicSlotListResponse = {
  items: [
    {
      id: DELIVERY_SLOT_1,
      slot_type: "DELIVERY",
      slot_date: "2026-12-06",
      starts_at: "2026-12-06T09:00:00Z",
      ends_at: "2026-12-06T11:00:00Z",
      cutoff_at: "2026-12-06T07:00:00Z",
      max_orders: 10,
      reserved_count: 4,
      remaining_capacity: 6,
      is_blocked: false,
      is_open: true,
    },
    {
      id: DELIVERY_SLOT_FULL,
      slot_type: "DELIVERY",
      slot_date: "2026-12-06",
      starts_at: "2026-12-06T12:00:00Z",
      ends_at: "2026-12-06T14:00:00Z",
      cutoff_at: "2026-12-06T10:00:00Z",
      max_orders: 5,
      reserved_count: 5,
      remaining_capacity: 0,
      is_blocked: false,
      is_open: false,
    },
  ],
  total: 2,
  quote: {
    slot_type: "DELIVERY",
    serviceable: true,
    reason_code: null,
    message: null,
    normalized_eircode: "D02 X285",
    matched_prefix: "D02",
    fee_incl_vat: "4.50",
    free_delivery_applied: false,
    free_delivery_threshold_eur: "60.00",
    min_order_eur: "15.00",
    merchandise_subtotal_incl_vat: "24.00",
    meets_min_order: true,
  },
};

const COLLECTION_SLOTS: PublicSlotListResponse = {
  items: [
    {
      id: COLLECTION_SLOT_1,
      slot_type: "COLLECTION",
      slot_date: "2026-12-06",
      starts_at: "2026-12-06T15:00:00Z",
      ends_at: "2026-12-06T16:00:00Z",
      cutoff_at: "2026-12-06T13:00:00Z",
      max_orders: 8,
      reserved_count: 1,
      remaining_capacity: 7,
      is_blocked: false,
      is_open: true,
    },
  ],
  total: 1,
  quote: {
    slot_type: "COLLECTION",
    serviceable: true,
    reason_code: null,
    message: null,
    normalized_eircode: null,
    matched_prefix: null,
    fee_incl_vat: "0.00",
    free_delivery_applied: false,
    free_delivery_threshold_eur: null,
    min_order_eur: "10.00",
    merchandise_subtotal_incl_vat: "24.00",
    meets_min_order: true,
  },
};

function makeJsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("Increment 3B Phase 1 — fulfilment, address, slot selection, and authoritative checkout preview", () => {
  beforeEach(() => {
    clearGuestCartEntries();
    mockRouter.push.mockReset();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    clearGuestCartEntries();
  });

  it("redirects/gates guests to sign in and blocks checkout if cart is empty or has warnings", async () => {
    const guestFetch = vi.fn(() =>
      Promise.resolve(makeJsonResponse({ authenticated: false, user: null, profile: null })),
    );
    vi.stubGlobal("fetch", guestFetch);

    const { unmount } = render(
      <StorefrontCartProvider>
        <CheckoutWorkspace />
      </StorefrontCartProvider>,
    );

    await waitFor(() => {
      expect(screen.getByRole("link", { name: /sign in to continue checkout/i })).toHaveAttribute(
        "href",
        "/account?next=/checkout",
      );
    });
    unmount();

    const warnedFetch = vi.fn((input: RequestInfo | URL) => {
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
            profile: PROFILE,
          }),
        );
      }
      if (url.endsWith("/api/cart")) {
        return Promise.resolve(makeJsonResponse({ ...BASE_CART, has_warnings: true }));
      }
      return Promise.resolve(makeJsonResponse({}, 404));
    });
    vi.stubGlobal("fetch", warnedFetch);

    render(
      <StorefrontCartProvider>
        <CheckoutWorkspace />
      </StorefrontCartProvider>,
    );

    await waitFor(() => {
      expect(screen.getByRole("link", { name: /review cart before checkout/i })).toHaveAttribute(
        "href",
        "/cart",
      );
    });
  });

  it("preselects default address, handles Eircode serviceability, switches to collection, and updates authoritative preview", async () => {
    let currentCart: CartResponse = BASE_CART;
    const previewRequests: Array<Record<string, unknown>> = [];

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
          profile: PROFILE,
        });
      }
      if (url.endsWith("/api/cart") && (!init?.method || init.method === "GET")) {
        return makeJsonResponse(currentCart);
      }
      if (url.endsWith("/api/checkout/config")) {
        return makeJsonResponse({
          payment_mode: "LOCAL_SIMULATED",
          stripe_publishable_key: null,
          local_simulation_enabled: true,
        });
      }
      if (url.endsWith("/api/customer/addresses")) {
        return makeJsonResponse([ADDRESS_DUBLIN, ADDRESS_OUTSIDE]);
      }
      if (url.includes("/api/slots?") && url.includes("type=DELIVERY")) {
        if (url.includes("eircode=H91")) {
          return makeJsonResponse({
            ...DELIVERY_SLOTS_D02,
            quote: {
              ...DELIVERY_SLOTS_D02.quote!,
              serviceable: false,
              reason_code: "OUTSIDE_DELIVERY_AREA",
              message: "Eircode H91 E123 is outside our local delivery catchment.",
              normalized_eircode: "H91 E123",
              matched_prefix: null,
            },
          });
        }
        return makeJsonResponse(DELIVERY_SLOTS_D02);
      }
      if (url.includes("/api/slots?") && url.includes("type=COLLECTION")) {
        return makeJsonResponse(COLLECTION_SLOTS);
      }
      if (url.endsWith("/api/cart/promo") && init?.method === "POST") {
        currentCart = {
          ...BASE_CART,
          promo_code: "FRESH4",
          discount_amount: "4.00",
          vat_total: "3.74",
          estimated_total_incl_vat: "20.60",
        };
        return makeJsonResponse(currentCart);
      }
      if (url.endsWith("/api/checkout/preview") && init?.method === "POST") {
        const body = JSON.parse(String(init.body)) as Record<string, unknown>;
        previewRequests.push(body);
        const isCollection = body.fulfilment_type === "COLLECTION";
        const hasPromo = body.promo_code === "FRESH4";
        const preview: CheckoutPreviewResponse = {
          fulfilment_type: isCollection ? "COLLECTION" : "DELIVERY",
          slot_id: String(body.slot_id),
          address_id: isCollection ? null : String(body.address_id),
          normalized_eircode: isCollection ? null : "D02 X285",
          promo_code: hasPromo ? "FRESH4" : null,
          items: [
            {
              product_id: WATER_ID,
              sku: "DRK-SPK-002",
              name: "Sparkling Ballygowan Water",
              ordered_qty: "4.000",
              pricing_unit: "UNIT",
              unit_display_label: "500 ml bottle",
              unit_price_incl_vat: "6.00",
              unit_deposit_eur: "0.15",
              vat_rate: "0.2300",
              substitution_pref: "ALLOW_SIMILAR",
              merchandise_gross_incl_vat: "24.00",
              discount_allocated: hasPromo ? "4.00" : "0.00",
              discounted_merchandise_incl_vat: hasPromo ? "20.00" : "24.00",
              vat_amount: hasPromo ? "3.74" : "4.49",
              deposit_amount: "0.60",
              line_total: hasPromo ? "20.60" : "24.60",
            },
          ],
          vat_buckets: [
            {
              vat_rate: "0.2300",
              merchandise_gross_incl_vat: hasPromo ? "20.00" : "24.00",
              merchandise_net_excl_vat: hasPromo ? "16.26" : "19.51",
              merchandise_vat_amount: hasPromo ? "3.74" : "4.49",
            },
          ],
          subtotal_incl_vat: "24.00",
          discount_amount: hasPromo ? "4.00" : "0.00",
          loyalty_points_to_redeem: 0,
          loyalty_discount_amount: "0.00",
          loyalty_available_points: 0,
          loyalty_max_redeemable_points: 0,
          estimated_points_earned: 0,
          loyalty_program_enabled: false,
          delivery_fee_incl_vat: isCollection ? "0.00" : "4.50",
          delivery_fee_vat: isCollection ? "0.00" : "0.84",
          deposit_total: "0.60",
          vat_total: hasPromo ? (isCollection ? "3.74" : "4.58") : isCollection ? "4.49" : "5.33",
          total_amount: hasPromo
            ? isCollection
              ? "20.60"
              : "25.10"
            : isCollection
              ? "24.60"
              : "29.10",
          tax_config_confirmed: true,
          min_order_eur: isCollection ? "10.00" : "15.00",
          meets_min_order: true,
          free_delivery_applied: false,
        };
        return makeJsonResponse(preview);
      }
      return makeJsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCartProvider>
        <CheckoutWorkspace />
      </StorefrontCartProvider>,
    );

    // Default delivery address selected and slots rendered (full slot is disabled)
    await waitFor(() => {
      expect(screen.getByText("14 Grafton Street")).toBeInTheDocument();
      expect(screen.getByText("6 left")).toBeInTheDocument();
      expect(screen.getByText("Full")).toBeInTheDocument();
    });

    const fullSlotButton = screen.getByRole("radio", { name: /full/i });
    expect(fullSlotButton).toBeDisabled();
    // Missing slot keeps Place Order disabled
    expect(screen.getByRole("button", { name: /place order/i })).toBeDisabled();

    // Select open delivery slot -> triggers authoritative POST /api/checkout/preview
    fireEvent.click(screen.getByRole("radio", { name: /6 left/i }));

    await waitFor(() => {
      expect(screen.getByText("€29.10")).toBeInTheDocument();
      expect(screen.getByText("€4.50")).toBeInTheDocument();
    });
    expect(previewRequests[0]).toMatchObject({
      fulfilment_type: "DELIVERY",
      address_id: ADDRESS_1_ID,
      slot_id: DELIVERY_SLOT_1,
    });

    // Apply promo code right inside checkout summary -> re-runs preview automatically
    fireEvent.change(screen.getByLabelText(/promo code/i), { target: { value: "FRESH4" } });
    fireEvent.click(screen.getByRole("button", { name: /^apply$/i }));

    await waitFor(() => {
      expect(screen.getByText("€25.10")).toBeInTheDocument();
      expect(screen.getByText("-€4.00")).toBeInTheDocument();
    });

    // Switch to outside-catchment Eircode address -> displays non-serviceable notice and blocks confirm
    fireEvent.click(screen.getByRole("radio", { name: /galway cottage/i }));
    await waitFor(() => {
      expect(
        screen.getByText("Eircode H91 E123 is outside our local delivery catchment."),
      ).toBeInTheDocument();
      expect(screen.getByRole("button", { name: /place order/i })).toBeDisabled();
    });

    // Switch to COLLECTION -> omits address_id, selects collection slot, updates authoritative total
    fireEvent.click(screen.getByRole("radio", { name: /store collection/i }));
    await waitFor(() => {
      expect(screen.getByText("7 left")).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("radio", { name: /7 left/i }));

    await waitFor(() => {
      expect(screen.getByText("€20.60")).toBeInTheDocument();
    });
    const lastPreview = previewRequests[previewRequests.length - 1]!;
    expect(lastPreview.fulfilment_type).toBe("COLLECTION");
    expect(lastPreview.address_id).toBeUndefined();
    expect(lastPreview.slot_id).toBe(COLLECTION_SLOT_1);
    expect(lastPreview.promo_code).toBe("FRESH4");
  });

  it("supports adding a new delivery address inline during checkout and disables order placement below min order", async () => {
    let addresses: CustomerAddressResponse[] = [];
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
          profile: PROFILE,
        });
      }
      if (url.endsWith("/api/cart")) {
        return makeJsonResponse(BASE_CART);
      }
      if (url.endsWith("/api/checkout/config")) {
        return makeJsonResponse({
          payment_mode: "LOCAL_SIMULATED",
          stripe_publishable_key: null,
          local_simulation_enabled: true,
        });
      }
      if (url.endsWith("/api/customer/addresses") && (!init?.method || init.method === "GET")) {
        return makeJsonResponse(addresses);
      }
      if (url.endsWith("/api/customer/addresses") && init?.method === "POST") {
        const body = JSON.parse(String(init.body)) as Omit<
          CustomerAddressResponse,
          "id" | "customer_id" | "created_at"
        >;
        const created: CustomerAddressResponse = {
          ...body,
          id: ADDRESS_1_ID,
          customer_id: PROFILE_ID,
          created_at: "2026-12-05T09:30:00Z",
        };
        addresses = [created];
        return makeJsonResponse(created, 201);
      }
      if (url.includes("/api/slots?")) {
        return makeJsonResponse(DELIVERY_SLOTS_D02);
      }
      if (url.endsWith("/api/checkout/preview") && init?.method === "POST") {
        const preview: CheckoutPreviewResponse = {
          fulfilment_type: "DELIVERY",
          slot_id: DELIVERY_SLOT_1,
          address_id: ADDRESS_1_ID,
          normalized_eircode: "D02 X285",
          promo_code: null,
          items: [],
          vat_buckets: [],
          subtotal_incl_vat: "24.00",
          discount_amount: "0.00",
          loyalty_points_to_redeem: 0,
          loyalty_discount_amount: "0.00",
          loyalty_available_points: 0,
          loyalty_max_redeemable_points: 0,
          estimated_points_earned: 0,
          loyalty_program_enabled: false,
          delivery_fee_incl_vat: "4.50",
          delivery_fee_vat: "0.84",
          deposit_total: "0.60",
          vat_total: "5.33",
          total_amount: "29.10",
          tax_config_confirmed: true,
          min_order_eur: "30.00",
          meets_min_order: false,
          free_delivery_applied: false,
        };
        return makeJsonResponse(preview);
      }
      return makeJsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCartProvider>
        <CheckoutWorkspace />
      </StorefrontCartProvider>,
    );

    // Starts with 0 saved addresses -> inline Add Delivery Address form appears automatically
    await waitFor(() => {
      expect(screen.getByLabelText("Address line 1")).toBeInTheDocument();
    });
    // Missing required delivery address keeps Place Order disabled
    expect(screen.getByRole("button", { name: /place order/i })).toBeDisabled();

    fireEvent.change(screen.getByLabelText("Address label"), { target: { value: "Home" } });
    fireEvent.change(screen.getByLabelText("Address line 1"), {
      target: { value: "14 Grafton Street" },
    });
    fireEvent.change(screen.getByLabelText("City"), { target: { value: "Dublin" } });
    fireEvent.change(screen.getByLabelText("County"), { target: { value: "Dublin" } });
    fireEvent.change(screen.getByLabelText("Eircode"), { target: { value: "D02 X285" } });
    fireEvent.click(screen.getByRole("button", { name: /use this address/i }));

    await waitFor(() => {
      expect(screen.getByText("14 Grafton Street")).toBeInTheDocument();
      expect(screen.getByText("6 left")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("radio", { name: /6 left/i }));

    await waitFor(() => {
      expect(screen.getByText(/minimum order of €30\.00/i)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: /place order/i })).toBeDisabled();
    });
  });

  it("invalidates in-flight preview responses when selection becomes invalid before resolution", async () => {
    let resolveDeferredPreview!: (resp: Response) => void;
    const deferredDeliveryPreview = new Promise<Response>((resolve) => {
      resolveDeferredPreview = resolve;
    });
    let previewCallCount = 0;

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
          profile: PROFILE,
        });
      }
      if (url.endsWith("/api/cart")) {
        return makeJsonResponse(BASE_CART);
      }
      if (url.endsWith("/api/checkout/config")) {
        return makeJsonResponse({
          payment_mode: "LOCAL_SIMULATED",
          stripe_publishable_key: null,
          local_simulation_enabled: true,
        });
      }
      if (url.endsWith("/api/customer/addresses")) {
        return makeJsonResponse([ADDRESS_DUBLIN]);
      }
      if (url.includes("/api/slots?") && url.includes("type=DELIVERY")) {
        return makeJsonResponse(DELIVERY_SLOTS_D02);
      }
      if (url.includes("/api/slots?") && url.includes("type=COLLECTION")) {
        return makeJsonResponse(COLLECTION_SLOTS);
      }
      if (url.endsWith("/api/checkout/preview") && init?.method === "POST") {
        previewCallCount += 1;
        if (previewCallCount === 1) {
          return deferredDeliveryPreview;
        }
        const collectionPreview: CheckoutPreviewResponse = {
          fulfilment_type: "COLLECTION",
          slot_id: COLLECTION_SLOT_1,
          address_id: null,
          normalized_eircode: null,
          promo_code: null,
          items: [],
          vat_buckets: [],
          subtotal_incl_vat: "24.00",
          discount_amount: "0.00",
          loyalty_points_to_redeem: 0,
          loyalty_discount_amount: "0.00",
          loyalty_available_points: 0,
          loyalty_max_redeemable_points: 0,
          estimated_points_earned: 0,
          loyalty_program_enabled: false,
          delivery_fee_incl_vat: "0.00",
          delivery_fee_vat: "0.00",
          deposit_total: "0.60",
          vat_total: "4.49",
          total_amount: "24.60",
          tax_config_confirmed: true,
          min_order_eur: "10.00",
          meets_min_order: true,
          free_delivery_applied: false,
        };
        return makeJsonResponse(collectionPreview);
      }
      return makeJsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCartProvider>
        <CheckoutWorkspace />
      </StorefrontCartProvider>,
    );

    // Wait for default delivery address + slots
    await waitFor(() => {
      expect(screen.getByRole("radio", { name: /6 left/i })).toBeInTheDocument();
    });
    expect(screen.getByRole("button", { name: /place order/i })).toBeDisabled();

    // Select delivery slot -> starts deferred preview request #1
    fireEvent.click(screen.getByRole("radio", { name: /6 left/i }));
    await waitFor(() => {
      expect(previewCallCount).toBe(1);
      expect(screen.getByText(/calculating authoritative totals/i)).toBeInTheDocument();
    });
    expect(screen.getByRole("button", { name: /place order/i })).toBeDisabled();

    // Switch to COLLECTION (clears selectedSlotId -> canFetchPreview becomes false)
    fireEvent.click(screen.getByRole("radio", { name: /store collection/i }));
    await waitFor(() => {
      expect(screen.getByText("7 left")).toBeInTheDocument();
      expect(screen.queryByText(/calculating authoritative totals/i)).not.toBeInTheDocument();
    });

    // Now resolve the earlier deferred DELIVERY preview response with €29.10
    resolveDeferredPreview(
      makeJsonResponse({
        fulfilment_type: "DELIVERY",
        slot_id: DELIVERY_SLOT_1,
        address_id: ADDRESS_1_ID,
        normalized_eircode: "D02 X285",
        promo_code: null,
        items: [],
        vat_buckets: [],
        subtotal_incl_vat: "24.00",
        discount_amount: "0.00",
        loyalty_points_to_redeem: 0,
        loyalty_discount_amount: "0.00",
        loyalty_available_points: 0,
        loyalty_max_redeemable_points: 0,
        estimated_points_earned: 0,
        loyalty_program_enabled: false,
        delivery_fee_incl_vat: "4.50",
        delivery_fee_vat: "0.84",
        deposit_total: "0.60",
        vat_total: "5.33",
        total_amount: "29.10",
        tax_config_confirmed: true,
        min_order_eur: "15.00",
        meets_min_order: true,
        free_delivery_applied: false,
      } satisfies CheckoutPreviewResponse),
    );

    // Allow microtasks to settle and verify stale DELIVERY preview cannot leak or enable Place Order
    await Promise.resolve();
    await Promise.resolve();

    expect(screen.queryByText("€29.10")).not.toBeInTheDocument();
    expect(screen.queryByText("Live Quote")).not.toBeInTheDocument();
    expect(screen.getByText("Estimate")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /place order/i })).toBeDisabled();

    // Selecting a valid collection slot triggers a fresh preview and enables Place Order
    fireEvent.click(screen.getByRole("radio", { name: /7 left/i }));
    await waitFor(() => {
      expect(screen.getByText("Live Quote")).toBeInTheDocument();
      expect(screen.getByRole("button", { name: /place order/i })).toBeEnabled();
    });
    expect(previewCallCount).toBe(2);
  });

  it("shows refresh control when zero open slots exist and recovers after 503 slot service outage", async () => {
    let slotCalls = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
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
          profile: PROFILE,
        });
      }
      if (url.endsWith("/api/cart")) {
        return makeJsonResponse(BASE_CART);
      }
      if (url.endsWith("/api/checkout/config")) {
        return makeJsonResponse({
          payment_mode: "LOCAL_SIMULATED",
          stripe_publishable_key: null,
          local_simulation_enabled: true,
        });
      }
      if (url.endsWith("/api/customer/addresses")) {
        return makeJsonResponse([]);
      }
      if (url.includes("/api/slots?")) {
        slotCalls += 1;
        if (slotCalls === 1) {
          return makeJsonResponse({ items: [], quote: null });
        }
        if (slotCalls === 2) {
          return makeJsonResponse(
            {
              error: {
                code: "SLOTS_UNAVAILABLE",
                message: "Slot service is temporarily unavailable.",
              },
            },
            503,
          );
        }
        return makeJsonResponse(COLLECTION_SLOTS);
      }
      return makeJsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCartProvider>
        <CheckoutWorkspace />
      </StorefrontCartProvider>,
    );

    fireEvent.click(await screen.findByRole("radio", { name: /store collection/i }));

    expect(await screen.findByText(/no open collection slots are available/i)).toBeVisible();
    expect(screen.getByRole("button", { name: /place order/i })).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: /refresh slots/i }));
    expect(await screen.findByText("Slot service is temporarily unavailable.")).toBeVisible();
    expect(screen.getByRole("button", { name: /place order/i })).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: /^retry$/i }));
    expect(await screen.findByRole("radio", { name: /7 left/i })).toBeVisible();
  });
});
