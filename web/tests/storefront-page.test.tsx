import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";

vi.mock("next/navigation", () => ({
  useRouter: () => ({
    push: vi.fn(),
    replace: vi.fn(),
    refresh: vi.fn(),
    back: vi.fn(),
    forward: vi.fn(),
    prefetch: vi.fn(),
  }),
}));

import StorefrontHomePage from "@/app/(storefront)/page";
import { CategoryImageFrame } from "@/components/storefront/category-image-frame";
import { HeroImageFrame } from "@/components/storefront/hero-image-frame";
import type { CategoryTreeNode, StorefrontProductListResponse } from "@/lib/catalogue/types";

const DAIRY_CAT_ID = "11111111-1111-4111-8111-111111111101";
const PRODUCE_CAT_ID = "11111111-1111-4111-8111-111111111102";
const DRINKS_CAT_ID = "11111111-1111-4111-8111-111111111103";

const SAMPLE_CATEGORIES: CategoryTreeNode[] = [
  {
    id: DAIRY_CAT_ID,
    name: "Dairy & Eggs",
    slug: "dairy-eggs",
    parent_id: null,
    sort_order: 1,
    image_url: null,
    is_active: true,
    created_at: "2026-01-10T10:00:00Z",
    children: [],
  },
  {
    id: PRODUCE_CAT_ID,
    name: "Fresh Produce",
    slug: "fresh-produce",
    parent_id: null,
    sort_order: 2,
    image_url: null,
    is_active: true,
    created_at: "2026-01-10T10:00:00Z",
    children: [],
  },
  {
    id: DRINKS_CAT_ID,
    name: "Drinks & Re-turn",
    slug: "drinks-return",
    parent_id: null,
    sort_order: 3,
    image_url: null,
    is_active: true,
    created_at: "2026-01-10T10:00:00Z",
    children: [],
  },
];

const FEATURED_PRODUCTS: StorefrontProductListResponse = {
  items: [
    {
      id: "33333333-3333-4333-8333-333333333333",
      sku: "DRY-MLK-001",
      name: "Organic Irish Whole Milk 2L",
      slug: "organic-irish-whole-milk-2l",
      description: "Rich pasture-raised organic Irish whole milk in a 2L family carton.",
      brand: "clonakilty",
      category_id: DAIRY_CAT_ID,
      pricing_unit: "UNIT",
      unit_display_label: "2 L",
      estimated_weight_grams: 2050,
      unit_price_incl_vat: "2.49",
      compare_at_price: null,
      tax_category_id: "55555555-5555-4555-8555-555555555555",
      tax_category: {
        id: "55555555-5555-4555-8555-555555555555",
        code: "ZERO_0",
        name: "Zero-rated Food",
        rate: "0.0000",
      },
      deposit_amount_eur: "0.00",
      image_url: "/images/products/organic-irish-whole-milk-2l.webp",
      dietary_tags: ["organic"],
      allergens: ["Milk"],
      barcode: "5390001000012",
      is_age_restricted: false,
      is_active: true,
      available_qty: "24.000",
      in_stock: true,
      low_stock: false,
      created_at: "2026-01-10T10:00:00Z",
      updated_at: "2026-01-12T10:00:00Z",
    },
  ],
  total: 1,
  limit: 4,
  offset: 0,
};

describe("StorefrontHomePage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("renders dominant hero photography, Shop Now CTA, Daily Aisles, Featured groceries, seasonal editorial band, and fulfilment links", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const url = input instanceof Request ? input.url : String(input);
        if (url.includes("/api/v1/categories")) {
          return Promise.resolve(
            new Response(JSON.stringify(SAMPLE_CATEGORIES), {
              status: 200,
              headers: { "content-type": "application/json" },
            }),
          );
        }
        return Promise.resolve(
          new Response(JSON.stringify(FEATURED_PRODUCTS), {
            status: 200,
            headers: { "content-type": "application/json" },
          }),
        );
      }),
    );

    const element = await StorefrontHomePage();
    render(element);

    // Dominant hero banner image + CTA
    const heroImg = screen.getByRole("img", {
      name: /abundant fresh produce, artisan sourdough loaf, and orchard fruit/i,
    });
    expect(heroImg).toHaveAttribute(
      "src",
      expect.stringContaining("storefront-hero.webp"),
    );
    expect(heroImg).toHaveAttribute("fetchpriority", "high");
    expect(heroImg).toHaveClass("object-cover");

    expect(
      screen.getByRole("heading", { name: /fresh groceries, delivered to your door\./i }),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /shop now/i })).toHaveAttribute(
      "href",
      "/catalogue",
    );

    // Daily Aisles preserved + dynamic category pills
    expect(screen.getByText("Daily Aisles")).toBeInTheDocument();
    expect(screen.getByText("Live Catalogue")).toBeInTheDocument();

    const vegImg = screen.getByRole("img", {
      name: /selection of fresh seasonal vegetables and produce/i,
    });
    expect(vegImg).toHaveAttribute("src", expect.stringContaining("fresh-vegetables.webp"));
    expect(vegImg.closest("a")).toHaveAttribute(
      "href",
      `/catalogue?category_id=${PRODUCE_CAT_ID}`,
    );

    const dairyImg = screen.getByRole("img", {
      name: /irish milk, free-range eggs, cheese, and dairy essentials/i,
    });
    expect(dairyImg).toHaveAttribute("src", expect.stringContaining("dairy-essentials.webp"));
    expect(dairyImg.closest("a")).toHaveAttribute(
      "href",
      `/catalogue?category_id=${DAIRY_CAT_ID}`,
    );

    expect(screen.getByRole("link", { name: "Drinks & Re-turn" })).toHaveAttribute(
      "href",
      `/catalogue?category_id=${DRINKS_CAT_ID}`,
    );

    // Featured groceries live products
    expect(
      screen.getByRole("heading", { name: /featured groceries/i }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Organic Irish Whole Milk 2L" }),
    ).toHaveAttribute("href", "/products/33333333-3333-4333-8333-333333333333");
    expect(screen.getByText("€2.49")).toBeInTheDocument();

    // Seasonal harvest & transparent EUR VAT/DRS editorial section (no fabricated deals)
    const seasonalImg = screen.getByRole("img", {
      name: /seasonal market harvest produce crate/i,
    });
    expect(seasonalImg).toHaveAttribute(
      "src",
      expect.stringContaining("seasonal-harvest.webp"),
    );
    expect(screen.getByText(/transparent vat & re-turn deposits/i)).toBeInTheDocument();

    // Delivery & collection fulfilment section links to valid routes
    expect(screen.getByRole("link", { name: /manage saved addresses/i })).toHaveAttribute(
      "href",
      "/account",
    );
    expect(screen.getByRole("link", { name: /track orders/i })).toHaveAttribute(
      "href",
      "/orders",
    );
  });

  it("degrades gracefully when backend is offline and falls back cleanly on hero or category image error", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("offline")));

    const element = await StorefrontHomePage();
    render(element);

    expect(
      screen.getByRole("heading", { name: /fresh groceries, delivered to your door\./i }),
    ).toBeInTheDocument();
    expect(screen.queryByText(/€\d+\.\d{2}/)).not.toBeInTheDocument();

    const vegLink = screen.getByRole("link", { name: /fresh vegetables/i });
    const dairyLink = screen.getByRole("link", { name: /dairy & essentials/i });
    expect(vegLink).toHaveAttribute("href", "/catalogue");
    expect(dairyLink).toHaveAttribute("href", "/catalogue");
    expect(
      screen.getByRole("link", { name: /browse full catalogue/i }),
    ).toHaveAttribute("href", "/catalogue");

    const { unmount } = render(
      <CategoryImageFrame
        src="/images/categories/fresh-vegetables.webp"
        alt="Fresh seasonal vegetables"
      />,
    );
    fireEvent.error(screen.getByRole("img", { name: "Fresh seasonal vegetables" }));
    expect(screen.getByTestId("category-image-fallback")).toBeInTheDocument();
    unmount();

    render(
      <HeroImageFrame
        src="/images/hero/storefront-hero.webp"
        alt="Hero market produce table"
      />,
    );
    fireEvent.error(screen.getByRole("img", { name: "Hero market produce table" }));
    expect(screen.getByTestId("hero-image-fallback")).toBeInTheDocument();
  });
});
