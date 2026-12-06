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
import type { CategoryTreeNode, StorefrontProductListResponse } from "@/lib/catalogue/types";

const DAIRY_CAT_ID = "11111111-1111-4111-8111-111111111101";
const PRODUCE_CAT_ID = "11111111-1111-4111-8111-111111111102";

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

  it("renders Daily Aisles photography, department links, Live Catalogue badge, and featured groceries", async () => {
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

    expect(
      screen.getByRole("heading", { name: /fresh groceries, delivered to your door\./i }),
    ).toBeInTheDocument();
    expect(screen.getByText("Daily Aisles")).toBeInTheDocument();
    expect(screen.getByText("Live Catalogue")).toBeInTheDocument();

    const vegImg = screen.getByRole("img", {
      name: /selection of fresh seasonal vegetables and produce/i,
    });
    expect(vegImg).toHaveAttribute(
      "src",
      expect.stringContaining("fresh-vegetables.webp"),
    );
    expect(vegImg).toHaveClass("object-cover");
    expect(vegImg.closest("a")).toHaveAttribute(
      "href",
      `/catalogue?category_id=${PRODUCE_CAT_ID}`,
    );

    const dairyImg = screen.getByRole("img", {
      name: /irish milk, free-range eggs, cheese, and dairy essentials/i,
    });
    expect(dairyImg).toHaveAttribute(
      "src",
      expect.stringContaining("dairy-essentials.webp"),
    );
    expect(dairyImg).toHaveClass("object-cover");
    expect(dairyImg.closest("a")).toHaveAttribute(
      "href",
      `/catalogue?category_id=${DAIRY_CAT_ID}`,
    );

    expect(
      screen.getByRole("heading", { name: /featured groceries/i }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Organic Irish Whole Milk 2L" }),
    ).toHaveAttribute("href", "/products/33333333-3333-4333-8333-333333333333");
    expect(screen.getByText("€2.49")).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: /view all groceries/i }),
    ).toHaveAttribute("href", "/catalogue");
  });

  it("degrades gracefully when backend is unavailable without static prices and falls back on image error", async () => {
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

    render(
      <CategoryImageFrame
        src="/images/categories/fresh-vegetables.webp"
        alt="Fresh seasonal vegetables"
      />,
    );
    const isolatedImg = screen.getByRole("img", { name: "Fresh seasonal vegetables" });
    fireEvent.error(isolatedImg);
    expect(screen.getByTestId("category-image-fallback")).toBeInTheDocument();
  });
});
